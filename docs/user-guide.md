# Anlaufstelle – Benutzerhandbuch

Dieses Handbuch richtet sich an Fachkräfte, Leitungen und Assistenzen in offenen Sprechstunden und Beratungsstellen, Kontaktläden, Notschlafstellen, Awareness-Teams, Frauenhäusern, der Jugendarbeit und anderen niedrigschwelligen sozialen Einrichtungen, die mit Anlaufstelle arbeiten.

Dieses Handbuch und die [FAQ](faq.md) sind innerhalb der Anwendung unter „Hilfe" (`/help/`) verlinkt (Refs #1904).

---

## Inhaltsverzeichnis

1. [Login und Passwort](#1-login-und-passwort)
2. [Zeitstrom](#2-zeitstrom)
   - [Strichliste](#strichliste)
   - [Arbeitszentrale](#2a-arbeitszentrale)
   - [Persönliche Listenansichten](#2b-persönliche-listenansichten)
   - [Wissensdatenbank](#2c-wissensdatenbank)
3. [Kontakt dokumentieren (Event erstellen)](#3-kontakt-dokumentieren-event-erstellen)
   - [Dateien-Übersicht](#3a-dateien-übersicht)
4. [Personen verwalten](#4-personen-verwalten)
5. [Hinweise und Aufgaben (WorkItems)](#5-hinweise-und-aufgaben-workitems)
6. [Suche](#6-suche)
7. [Statistik und Export](#7-statistik-und-export)
8. [PWA installieren und Offline arbeiten](#8-pwa-installieren-und-offline-arbeiten)
9. [Rollen und Berechtigungen](#9-rollen-und-berechtigungen)
10. [Fallmanagement](#10-fallmanagement)

---

## 1. Login und Passwort

### Anmelden

> **Sprache vor der Anmeldung:** Auf der Anmeldeseite und in der Demo-Auswahl können Sie mit **DE/EN** die Sprache wählen. Direkte Links mit `?lang=en` oder `?lang=de` funktionieren auch ohne Anmeldung auf öffentlichen Seiten. Die Wahl wird im Sprachcookie gespeichert und bleibt über die Anmeldung bzw. den Demo-Start erhalten; die Kontopräferenz geteilter Demo-Konten wird dabei nicht verändert. Ohne Besuchswahl gilt nach der Anmeldung die Kontosprache, davor Deutsch. Betreibertexte werden nicht automatisch übersetzt.

1. Rufen Sie die Anlaufstelle-Adresse Ihrer Einrichtung im Browser auf (z. B. `https://anlaufstelle.meine-einrichtung.de`).
2. Sie werden automatisch zur Anmeldeseite weitergeleitet (`/login/`).
3. Geben Sie Ihren **Benutzernamen** und Ihr **Passwort** ein.
4. Klicken Sie auf **Anmelden**.

> **Hinweis:** Wenn Ihnen beim ersten Login mitgeteilt wurde, dass Sie das Passwort ändern müssen, werden Sie direkt nach der Anmeldung auf die Passwort-Änderungsseite weitergeleitet.

> **Konto gesperrt nach mehreren Fehlversuchen?** Nach **10 fehlgeschlagenen Anmeldungen innerhalb von 15 Minuten** von derselben IP-Adresse wird Ihr Konto für Anmeldungen von dieser Adresse gesperrt. Die Systemadministration (`super_admin`) ist von dieser Kontosperre ausgenommen; Ratelimits und 2FA bleiben davon unberührt. Während der Sperre wird auch das richtige Passwort abgelehnt, und die Login-Seite zeigt dieselbe Meldung wie bei einem falschen Passwort; darunter steht bei jedem Fehlversuch derselbe Hinweis, dass ein Konto nach mehreren Fehlversuchen gesperrt sein kann, und wie Sie es entsperren (#3232). Die Sperre endet von selbst, sobald weniger als 10 Fehlversuche in den letzten 15 Minuten liegen — ohne neue Fehlversuche spätestens 15 Minuten nach dem letzten. Ein weiterer Versuch mit falschem oder richtigem Passwort zählt mit und hält die Sperre aufrecht. Unabhängig davon nimmt die Anmeldung höchstens 5 Versuche pro Minute von derselben IP-Adresse und 10 pro Stunde für denselben Benutzernamen an; darüber zeigt der Browser statt der Login-Seite nur eine leere Fehlerseite (HTTP 429), und es hilft nur Abwarten, bis das Zeitfenster endet. Nach zehn Fehlversuchen ist das häufig zuerst zu sehen; diese abgewiesenen Versuche zählen für die Sperre nicht. Die Sperre selbst heben Sie schneller über drei Selbsthilfe-Wege auf der Login-Seite auf (Refs #869):
>
> - **Passwort vergessen?** — Klassischer Reset per E-Mail. Wenn Sie ein neues Passwort setzen, wird Ihr Konto automatisch entsperrt.
> - **Konto entsperren per E-Mail** — Schickt Ihnen einen Entsperr-Link an Ihre hinterlegte E-Mail-Adresse, der 30 Minuten gültig ist. Kein neues Passwort nötig.
> - **Backup-Code einlösen** — Wenn Sie 2FA aktiviert haben, geben Sie Username + einen Ihrer Backup-Codes ein. Jeder Code ist einmalig.
>
> Eine Entsperrung hebt das Anmeldelimit von 10 Versuchen pro Stunde je Benutzername nicht auf; ist es ausgeschöpft, hilft nur Abwarten bis zum Ende des Stundenfensters. Wenn keiner dieser Wege funktioniert, bitten Sie die Anwendungsbetreuung Ihrer Einrichtung um Entsperrung (Verwaltung → Zugänge). Alle Vorgänge werden im Audit-Log protokolliert.

> **Ist Ihre Einrichtung archiviert?** Wenden Sie sich an die Systemverwaltung. Nur sie kann die Einrichtung wieder aktivieren. Die allgemeine Fehlermeldung bei der Anmeldung lässt offen, ob Ihre Einrichtung archiviert ist.

### Passwort ändern

1. Klicken Sie auf Ihren Namen am Fuß der Sidebar (mobil: **Mehr → Profil**), um **Mein Profil** zu öffnen.
2. Wählen Sie **Passwort ändern** (URL: `/password-change/`).
3. Geben Sie Ihr aktuelles Passwort ein.
4. Geben Sie das neue Passwort zweimal ein.
5. Klicken Sie auf **Passwort ändern**.

> **Tipp:** Wählen Sie ein sicheres Passwort (mindestens 12 Zeichen, Groß-/Kleinbuchstaben, Ziffern). Das System prüft die Mindestanforderungen.

> **Einladung neuer Nutzer:** Die erste Einladung an neue Nutzer kommt jetzt per Token-Link (kein Klartext-Initialpasswort mehr). Beim ersten Klick auf den Link legen Sie selbst ein Passwort fest.

### Zwei-Faktor-Authentifizierung (2FA)

Die Anlaufstelle unterstützt zeitbasierte Einmalcodes (TOTP) als zweiten Faktor beim Login. In Produktion ist 2FA für alle Rollen verpflichtend: für Systemadministration und Anwendungsbetreuung sofort, für Leitung, Fachkraft und Assistenz nach einer Übergangsfrist von 30 Tagen ab der ersten Anmeldung. Während der Frist erinnert ab 14 verbleibenden Tagen ein Hinweis; danach führt die Anmeldung direkt zur Einrichtung. Der Betrieb kann diese Rollenvorgabe ändern, und die Anwendungsbetreuung kann 2FA zusätzlich für einzelne Zugänge oder die ganze Einrichtung sofort verpflichtend machen. Wo keine Pflicht besteht, können Sie 2FA freiwillig aktivieren.

**Einrichtung (einmalig):**

1. Name am Fuß der Sidebar (mobil: **Mehr → Profil**) → **Mein Profil → 2FA verwalten** (URL: `/mfa/settings/`).
2. **2FA einrichten** klicken → QR-Code wird angezeigt.
3. Eine Authenticator-App installieren und den QR-Code scannen. Getestete Apps:
   - **Google Authenticator** (Android/iOS)
   - **Microsoft Authenticator** (Android/iOS)
   - **Authy** (Android/iOS/Desktop)
   - **FreeOTP / FreeOTP+** (Android, Open Source)
   - **1Password**, **Bitwarden**, **Proton Pass** (als integrierter Authenticator)
4. Den 6-stelligen Code aus der App eingeben und **Bestätigen & aktivieren** klicken.
5. Die angezeigten Backup-Codes sicher verwahren, die Pflicht-Checkbox **Ich habe die Codes sicher gespeichert.** aktivieren und bestätigen. Erst dieser Schritt schließt die Einrichtung ab. Wer die Seite vorher verlässt, beginnt beim nächsten Aufruf wieder unter `/mfa/setup/`.

> **Tipp:** Falls der QR-Code nicht scannbar ist, tippen Sie auf **Secret manuell eingeben** und übertragen die Zeichenkette in die App (Feld „Secret" / „Schlüssel" — Base32, ohne Leerzeichen). Wählen Sie in der App den Typ **TOTP / zeitbasiert**.

**Login mit 2FA:**

1. Benutzername und Passwort wie gewohnt eingeben.
2. Auf der folgenden Seite den aktuell in der App angezeigten 6-stelligen Code eintippen.
3. Der Code ist jeweils **30 Sekunden** gültig — falls er abläuft, einfach den nächsten nehmen.

Nach mehreren falschen Eingaben drosselt `django-otp` weitere Prüfungen zunehmend. Während dieser Wartezeit kann deshalb auch ein korrekter Code abgewiesen werden; warten Sie die Sperrfrist ab, statt weitere Codes direkt hintereinander einzugeben.

**2FA deaktivieren:**

Unter `/mfa/settings/` → **2FA deaktivieren**. Damit verfallen auch Ihre Backup-Codes; sie entsperren den Zugang danach nicht mehr. Dies ist **nicht möglich**, wenn 2FA für Sie verpflichtend ist — über Ihre Rolle, Ihre Einrichtung oder Ihren Zugang. In diesem Fall wenden Sie sich an Ihre Administration.

**Backup-Codes (für den Notfall):**

Bei der 2FA-Einrichtung erhalten Sie **10 einmalig nutzbare Backup-Codes**. Bewahren Sie diese sicher auf — z. B. ausgedruckt im Geldbeutel oder im Passwort-Manager. Falls Sie Ihr Telefon verlieren oder die Authenticator-App zurückgesetzt wurde, können Sie am 2FA-Login einen Backup-Code statt eines TOTP-Codes eingeben. Jeder Code funktioniert nur einmal.

> **Alle Codes verbraucht oder verloren?** Wenden Sie sich an die Anwendungsbetreuung Ihrer Einrichtung. Sie kann Ihren zweiten Faktor zurücksetzen: Dabei werden alle Authenticator-Apps, Passkeys und Backup-Codes Ihres Zugangs entfernt, und Sie werden überall abgemeldet. Ihr Passwort bleibt gültig. Ist 2FA für Sie verpflichtend, richten Sie bei der nächsten Anmeldung 2FA und neue Backup-Codes ein.

**Neues Authenticator-Gerät einrichten:** Nach der Anmeldung mit TOTP oder Backup-Code unter `/mfa/settings/` **Neues Gerät einrichten** wählen. Wenn Sudo verlangt wird, Passwort und einen aktuellen TOTP- oder weiteren unbenutzten Backup-Code eingeben. Den neuen QR-Code scannen, den Code der neuen App bestätigen, die neuen Backup-Codes speichern und quittieren. Erst die Quittung ersetzt die bisherigen bestätigten Authenticator-Geräte; Ihre Passkeys bleiben erhalten. Das funktioniert auch bei verpflichtender 2FA. Ein Backup-Code-Login allein ersetzt das Gerät nicht. Gerätewechsel, freiwillige Deaktivierung und das Entfernen eines Passkeys widerrufen alle anderen angemeldeten Sitzungen dieses Kontos ohne Sitzungsscan; diese werden bei ihrer nächsten Anfrage abgemeldet. Das Entfernen des letzten bestätigten zweiten Faktors wird abgewiesen. Die ausführende Sitzung bleibt angemeldet und erhält eine neue Sitzungs-ID. Geräteänderung, Widerruf und Audit werden gemeinsam gespeichert; bei einem Fehler bleibt der bisherige Faktor gültig und der Vorgang kann erneut bestätigt werden. Das Passwort bleibt gültig; bereits ausgestellte Passwort-Reset- und Einladungslinks können durch die Hashänderung ungültig werden. Der Offline-Salt bleibt unverändert. Offline-Geräte ohne Verbindung sind nicht fernlöschbar; bei Wiederverbindung verlangt der bestehende Widerrufscheck eine neue Anmeldung und hält ausstehende Übertragungen zurück. Ohne nutzbaren zweiten Faktor bleibt der Admin-Reset der Rückfallweg.

**Passkey entfernen und Passwort erneut bestätigen:** Wird beim Entfernen eines Passkeys eine erneute Bestätigung verlangt, geben Sie Ihr Passwort und gegebenenfalls einen aktuellen TOTP- oder unbenutzten Backup-Code ein. Danach kehren Sie zu den 2FA-Einstellungen zurück. Der Passkey ist noch vorhanden; wählen Sie erneut **Entfernen**, um die Aktion auszuführen. Die zuvor abgesendete Aktion und ihre Formulardaten werden nicht automatisch wiederholt.

**Bisherige Backup-Codes ersetzen:** Vor dieser Härtung erzeugte Codes sind ungültig. Erzeugen Sie mit Ihrer funktionierenden Authenticator-App neue Codes; ohne nutzbaren Faktor wenden Sie sich an die Anwendungsbetreuung. Auch nach einer Änderung des Serverschlüssels (`SECRET_KEY`) brauchen Sie neue Codes.

**Passkey / Sicherheitsschlüssel (optional, zusätzlich zur Authenticator-App):**

Ergänzend zur Authenticator-App können Sie einen **Passkey** als zweiten Faktor hinterlegen — z. B. die Biometrie Ihres Geräts (Fingerabdruck/Gesicht), ein Smartphone oder einen USB-Sicherheitsschlüssel (FIDO2). Ein Passkey ist phishing-resistent, weil er an die Adresse der Anwendung gebunden ist.

1. Richten Sie **zuerst** die Authenticator-App (TOTP) ein — ein Passkey ist nur **zusätzlich** dazu möglich. So bleiben Ihre Backup-Codes der Wiederherstellungspfad, falls ein Passkey verloren geht.
2. Unter `/mfa/settings/` im Abschnitt **Passkeys** auf **Passkey hinzufügen** klicken und den Anweisungen des Browsers folgen.
3. Sie können mehrere Passkeys registrieren (z. B. Laptop und Smartphone) und einzelne wieder **entfernen** (verlangt eine erneute Bestätigung Ihres Passworts/2FA).

Beim Login bietet die 2FA-Seite dann **Mit Passkey anmelden** an — alternativ nutzen Sie weiterhin die Authenticator-App oder einen Backup-Code.

> **Hinweis:** Passkeys sind an die Web-Adresse gebunden. Ein auf `dev.anlaufstelle.app` registrierter Passkey funktioniert nicht auf einer anderen Adresse — registrieren Sie ihn dort, wo Sie die Anwendung tatsächlich nutzen.

### Abmelden

Klicken Sie am Fuß der Sidebar (mobil unter **Mehr**) auf **Abmelden**. Aus Datenschutzgründen werden Sie nach einer konfigurierten Inaktivitätszeit automatisch abgemeldet (Standard: 30 Minuten).

Ein Klick auf **Abmelden** löscht alle Offline-Daten auf diesem Gerät, und es kommt keine Rückfrage. Übertragen Sie deshalb vorher Ihre Einträge und klären Sie unter `/offline/conflicts/` alles unter **Wartet auf Entscheidung** und **Nicht übertragbar**: Diese Einträge werden nicht von selbst übertragen. Was die beiden Listen enthalten, steht unter [Offline-Erfassung](#offline-erfassung-streetwork).

### Schnell verlassen

Der rote Knopf **Schnell verlassen** steht am Desktop rechts in der Kopfzeile. Am Handy steht **Verlassen** links neben der Suche. Der Knopf bleibt beim Scrollen erreichbar und ist für Situationen gedacht, in denen jemand mitliest oder unerwartet neben Ihnen steht, etwa am Empfangsplatz, im Frauenhaus oder bei der Dokumentation an einem öffentlichen Ort.

Der Knopf ist standardmäßig sichtbar. Unter **Mein Profil → Mitschauen-Schutz** können Sie **Knopf ‚Verlassen‘ anzeigen** aus- und wieder einschalten. Die Tastenkürzel funktionieren in beiden Einstellungen. Auf Geräten ohne Tastatur gibt es dann keinen Schnellausstieg mehr, wenn der Knopf ausgeblendet ist.

Die Anwendungsbetreuung kann den Mitschauen-Schutz für Ihre ganze Einrichtung ausschalten (Voreinstellung: an, #3098). Dann gibt es auf den Seiten Ihrer Einrichtung weder den Knopf noch die Tastenkürzel noch den Sichtschutz, und der Abschnitt **Mitschauen-Schutz** fehlt in **Mein Profil**.

Online gilt beim Laden jeder Seite der Stand Ihrer Einrichtung. Offline-Ansichten einschließlich der Hinweisseite `/offline/` übernehmen Zieladresse und Sichtschutz von Ihrem Gerät, zeigen den Knopf aber, bis sie mit Serververbindung den Stand Ihrer Sitzung abgefragt haben. Öffnen Sie eine Offline-Ansicht ohne Serververbindung, ist der Knopf dort deshalb sichtbar, auch wenn der Mitschauen-Schutz ausgeschaltet oder der Knopf ausgeblendet ist. Nach jeder Änderung auf dem Gerät zeigen offene Seiten den Knopf, bis die eigene Sitzung den Stand bestätigt; offline bis zum Neuladen. Als Änderung zählt, wenn eine Seite in einem anderen Tab desselben Browsers den Stand des Mitschauen-Schutzes speichert oder löscht. Das kann auch eine Seite eines anderen Kontos sein. Ohne gespeicherten Stand gilt die Vorgabe: Der Knopf ist sichtbar.

Ein Klick bewirkt drei Dinge in dieser Reihenfolge:

1. Der Bildschirminhalt wird **sofort verdeckt**.
2. Mit Serververbindung wird die **Abmeldung angefordert**; der Seitenwechsel wartet nicht auf deren Bestätigung. Die Hinweisseite `/offline/` fordert keine Server-Abmeldung an.
3. Der Browser wechselt auf eine **neutrale Seite** (welche, legt Ihre Einrichtung fest; Standard ist die Startseite von Wikipedia).

Dieselbe Aktion lösen zwei **Tastenkürzel** aus, auch aus einem Eingabefeld heraus:

| Kürzel | Hinweis |
|---|---|
| `Strg` + `Umschalt` + `X` | auf dem Mac `Cmd` + `Umschalt` + `X` |
| `Umschalt` + `Esc` | Alternative, wenn die erste Kombination belegt ist |

> **Ungespeicherte Eingaben gehen dabei verloren.** Das ist kein Sonderverhalten des Knopfs: Jede Abmeldung räumt die lokal zwischengespeicherten Entwürfe ab. Wenn Sie Zeit haben, speichern Sie vorher; wenn nicht, ist der Schutz wichtiger als der Entwurf.

Kommt eine angemeldete Online-Seite beim **Zurück** aus dem Browsercache, verdeckt sie sich und lädt neu. Nach erfolgreicher Abmeldung erscheint die Anmeldemaske. Offline-Ansichten einschließlich der online geöffneten Personenvorschau laden bei dieser Rückkehr nicht automatisch neu; dort kann bereits angezeigter Inhalt erhalten bleiben. Schließen Sie weitere offene Ansichten deshalb nach dem Verlassen.

**Ohne Internetverbindung** funktioniert der Knopf ebenfalls: Der Inhalt wird verdeckt, der lokale Schlüssel für die Offline-Daten wird gelöscht und der Browser wechselt auf die neutrale Seite. Eine Abmeldung am Server ist offline nicht möglich — dafür sind die Offline-Daten ohne erneute Anmeldung nicht mehr lesbar, die verschlüsselten Daten bleiben zunächst auf dem Gerät. Ein Neustart löscht sie nicht. Abgelaufene Offline-Bestände (nach 48 Stunden) räumt die App erst mit geladenem Schlüssel auf, etwa beim Öffnen nach erneuter Anmeldung; noch nicht übertragene Einträge werden durch diesen Fristablauf nicht gelöscht.

#### Was der Knopf nicht leisten kann

Sicher ist eines: **Ihr Bildschirm ist sofort leer.** Alles Weitere versucht die Anwendung so gut sie kann — vier Grenzen bleiben, und sie stehen hier, statt verschwiegen zu werden:

- **Der Browser-Verlauf.** Der Knopf ersetzt nur den *aktuellen* Verlaufseintrag. Alle Seiten, die Sie in dieser Sitzung vorher geöffnet haben, stehen weiter in der Chronik des Browsers (`Strg`+`H`) — mit Adresse und Seitentitel, und der Titel einer Personenseite enthält das Pseudonym. **Empfehlung:** Löschen Sie den Verlauf am Ende der Schicht, oder arbeiten Sie auf gemeinsam genutzten Geräten in einem privaten Fenster.
- **Ein zweites offenes Fenster.** Der Knopf wirkt auf das Fenster, in dem Sie ihn drücken. Ein zweiter offener Tab zeigt seinen bereits geladenen Inhalt weiter, bis dort etwas angeklickt oder neu geladen wird — dann landet auch er auf der Anmeldemaske. Sein Zugriff auf die lokalen Offline-Daten wird mitgesperrt, sobald die Löschung im ersten Fenster geklappt hat (siehe nächster Punkt). **Empfehlung:** Mit einem Fenster arbeiten und zweite Fenster vorher schließen.
- **Eine abgerissene Verbindung.** Die Abmeldung geht ohne Wartezeit an den Server. Ist genau in diesem Moment kein Netz da, kann sie verloren gehen; die Sitzung endet dann erst durch den Inaktivitäts-Timeout (Standard 30 Minuten) bzw. die maximale Sitzungsdauer.
- **Ein hängendes oder fehlgeschlagenes Löschen des lokalen Schlüssels.** Die Anwendung wartet vor dem Wechsel eine halbe Sekunde darauf, dass der Schlüssel für die Offline-Daten wirklich gelöscht ist — im Regelfall reicht das. Klappt es in dieser Zeit nicht, wird trotzdem gewechselt (Ihr Bildschirm ist wichtiger), und der Schlüssel bleibt bis zur nächsten regulären Abmeldung, bis zur automatischen Sperre nach längerer Untätigkeit oder bis zum Ablauf der 48-Stunden-Offline-Berechtigung bestehen. Wer das Gerät danach öffnet, kann die lokal gespeicherten Daten also unter Umständen noch sehen. **Empfehlung:** Lassen Sie das Gerät nach dem Verlassen nicht unbeaufsichtigt liegen.

### Sichtschutz bei Fenster- oder Tab-Wechsel

Ihre Einrichtung kann zusätzlich den **Sichtschutz** einschalten (Voreinstellung: aus). Ist er aktiv, legt sich eine neutrale Fläche über den Inhalt, sobald das Fenster den Fokus verliert oder der Tab in den Hintergrund geht — etwa beim Wechsel in ein anderes Programm.

Zum Weiterarbeiten klicken Sie auf **Fortfahren** oder drücken `Enter` bzw. die Leertaste. Der Cursor steht danach wieder dort, wo er vorher stand. Es läuft kein Countdown und nichts bewegt sich; die Fläche bleibt, bis Sie sie freigeben.

---

### Datum und Uhrzeit eingeben

Bei geladenem JavaScript folgen Datumsfelder der gewählten App-Sprache: Deutsch `TT.MM.JJJJ`, Englisch `YYYY-MM-DD`. Uhrzeiten werden im 24-Stunden-Format `HH:MM` eingegeben; Felder mit Sekundengenauigkeit erlauben zusätzlich `:SS`. Das gilt auch für vorbereitete Offline-Formulare. Ohne JavaScript bleiben native Browserfelder erhalten; deren Anzeige richtet sich nach dem Browser.

Über den Knopf am Feld öffnen Sie den Kalender oder die Uhrzeitauswahl des Browsers. Der gewählte Wert erscheint im Format der App-Sprache. Je nach Browser steht die Uhrzeitauswahl direkt unter dem Feld zur Verfügung.

Ungültige Kalendertage (zum Beispiel `30.02.2026`) und Werte außerhalb der erlaubten Grenzen verhindern das Absenden. Korrigieren Sie den Wert im angezeigten Format. Die Auswahl zur doppelten Stunde bei der Zeitumstellung bleibt erhalten.

## 2. Zeitstrom

Der **Zeitstrom** (`/timeline/`) führt Kontakte, Systemaktivitäten, Aufgaben und Hausverbote in einem chronologischen Tagesfeed zusammen. Die [Startseite Ihrer Rolle](#2a-arbeitszentrale) öffnet sich unter `/`. Ältere Links auf `/` mit Zeitstrom-Filtern wie Datum oder Schicht gelten nicht mehr: Angemeldet und mit Netzverbindung erhalten Sie „Seite nicht gefunden“ (404). Speichern Sie solche Lesezeichen unter `/timeline/` neu. Stehen noch die Einrichtung oder Abfrage des zweiten Faktors oder ein Passwortwechsel aus, führen alte Links (auch mit `?view=uebergabe`) wie jede Seite zuerst dorthin; erst danach antworten sie mit 404.

Auf dem Handy steht der Titel der Hauptliste neben **Verlassen**. Auf Seiten mit Rücklink finden Sie dort den Rückweg. Die Lupe öffnet das Suchfeld. Mit **Esc** schließen Sie es und kehren zum Suchknopf zurück.

Screenshots: [Zeitstrom am Desktop](screenshots/zeitstrom.webp) · [Zeitstrom mobil](screenshots/zeitstrom-mobil.webp).

### Schnellaktionen

In der Desktop-Seitenleiste klappt **Neu erstellen** die für Ihre Rolle verfügbaren Aktionen auf. Dazu gehören **Ereignis** und ab der Rolle Fachkraft auch **Person**, **Aufgabe** und **Fall**. Mit Escape schließen Sie das Menü und kehren zum Auslöser zurück. Mobil öffnet die bevorzugte Aktion direkt das Formular. Der Knopf daneben öffnet die Aktionsliste. Angepinnte Favoriten stehen zuerst, in der Reihenfolge des Anpinnens.

Unter **Reihenfolge** wählen Sie **Für mich** (häufig und kürzlich genutzt), **Zuletzt genutzt** oder **Fest**. Automatische Umordnung erfolgt erst beim nächsten Seitenaufruf; bewusstes Anpinnen oder Umstellen wirkt sofort und erhält den Tastaturfokus. Pins, Modus und begrenzte Aufrufhistorie bleiben in diesem Browser getrennt nach Konto und Einrichtung; es werden keine Formular- oder Kontaktdaten gespeichert. Ohne JavaScript bleiben die direkten Links nutzbar; blockierter Browserspeicher verhindert das Arbeiten nicht.

### Was der Zeitstrom zeigt

Der Feed fasst vier Quellen des aktuellen Tages zusammen:

| Quelle | Was wird angezeigt |
|--------|--------------------|
| **Kontakte** (Events) | Dokumentationseinträge mit Vorschaufeldern |
| **Aktivitäten** | System-Operationen (erstellt, bearbeitet, gelöscht …) |
| **Aufgaben** (WorkItems) | Hinweise und Aufgaben mit Priorität und Status |
| **Hausverbote** | Aktive Hausverbote — zusätzlich als rote Zeilen oben (siehe [Hausverbot-Banner](#hausverbot-banner)) |

**Kopfzeile.** Ganz oben steht eine einzige Zeile mit dem Titel, dem Datumswechsler und der Schicht-Auswahl. Die Schicht wird nur dort genannt. Am Desktop bündelt **Neu** ab der Rolle Fachkraft die Aktionen **Aufgabe erstellen** und **Person anlegen**. Am Handy sind Datum und Schicht ein gemeinsames Tipp-Ziel, das ein Auswahlblatt von unten öffnet; **Schließen**, die Escape-Taste oder ein Tipp neben das Blatt schließen es wieder, der Fokus kehrt zum Tipp-Ziel zurück.

**Kennzahlenzeile.** Im Feed steht direkt unter der Kopfzeile eine Zeile mit Zahlen (am Handy seitlich scrollbar). Die Zahlen mit Pfeil führen zu den zugehörigen Listen:

- **Kontakte im Dienst** — dokumentierte Kontakte der gewählten Schicht und des gewählten Tages (ohne gewählte Schicht heißt die Zahl **Kontakte heute**, an einem früheren Tag **Kontakte an diesem Tag**). Der Link öffnet die Ereignisliste mit denselben Filtern und dem Zusatz „ohne Strichliste“; Striche zählen hier nicht mit.
- **gezählt (Strichliste)** — Strichlisten-Einträge im Live-Fenster, einschließlich Einträgen inzwischen deaktivierter Typen; nur sichtbar, wenn die Strichliste sichtbar ist. Der Link öffnet die Ereignisliste mit „nur Strichliste“ und demselben Zeitfenster. Die Kacheln zählen weiterhin alle anonymen Kontakte ihres Typs; ihre Summe kann deshalb von dieser Zahl abweichen.
- **meine Aufgaben** und **überfällig** — offene Aufgaben, die Ihnen zugewiesen sind (nicht die unzugewiesenen Teamaufgaben); „überfällig“ steht rot, sobald die Zahl größer als null ist.
- **Hausverbote aktiv** — nur sichtbar, wenn Hausverbote bestehen; sie steht ganz vorn in der Zeile, damit sie auch am Handy ohne seitliches Scrollen zu sehen ist. Die Einzelheiten stehen direkt darunter und lassen sich über diese Zahl aus- und einblenden (siehe [Hausverbot-Banner](#hausverbot-banner)).

Die Zeile gilt für alle Rollen mit Zeitstrom-Zugang. Die Zahlen aktualisieren sich mit jedem Strich, mit **Rückgängig**, beim Wechsel von Schicht oder Filter und im Hintergrund, wenn andere Personen etwas ändern. Die Übergabe zeigt stattdessen die vollständige Zusammenfassung der Schicht.

In der rechten Seitenspalte steht die Team-Fokusbox **„Team-Aufgaben mit Handlungsbedarf“** mit bis zu **8 Einträgen**, unabhängig von der Zuweisung. Die Plätze werden in dieser Reihenfolge vergeben – **Überfällig**, **Heute fällig**, **Dringend · Wichtig** und **In Bearbeitung**. Jede Aufgabe erscheint nur in der ersten passenden Gruppe. Innerhalb jeder Gruppe entscheiden zuerst Fälligkeitstag und Uhrzeit, dann Priorität und Erstellzeit. Aufgaben ohne Uhrzeit stehen am jeweiligen Tag zuerst. Offene normale Aufgaben ohne Frist bleiben über **Zur Aufgabenübersicht** erreichbar.

### Strichliste

Wenn die Verwaltung geeignete Dokumentationstypen freigegeben hat, steht im Zeitstrom die **Strichliste**. Sie zählt anonyme Kontakte je Typ im aktuellen Zeitfenster. Läuft gerade eine Schicht, gilt deren Zeitfenster; sonst der heutige Kalendertag.

Über den Kacheln steht nur das Zeitfenster (zum Beispiel `14:00–22:00`; überschreitet es Mitternacht, steht `22:00–06:00 (+1)`), nicht noch einmal Schicht und Datum — beides nennt die Kopfzeile.

Jeder Typ erscheint als **Kachel** mit großem Zähler, Aktionsmarke (`+1` oder `+ …`) und Typname. Die ganze Kachel ist die Tippfläche; sie leuchtet nach einem Strich kurz auf. Ist ein Strich noch nicht an den Server übertragen, steht dessen Status auf der Kachel.

- **Ohne Pflichtfelder:** Ein Tipp auf die Kachel (`+1`) legt sofort einen anonymen Kontakt an.
- **Mit Zahlen-Pflichtfeldern:** Die Kachel trägt die Marke `+ …`; ein Tipp öffnet eine kompakte Werteingabe, am Desktop als Popover an der Kachel, am Handy als Fenster von unten. Die Kacheln verschieben sich dabei nicht. **Abbrechen**, die Escape-Taste oder ein Klick außerhalb schließen die Eingabe, der Fokus kehrt zur Kachel zurück. Tragen Sie alle Pflichtwerte ein und wählen Sie **Kontakt zählen**. Das erzeugt genau einen anonymen Kontakt. Bei einem Spritzentausch gehören zum Beispiel Ausgabe und Rückgabe zu demselben Kontakt, statt mehrere Kontakte zu zählen. Unter dem Typnamen stehen Schicht, Datum und Uhrzeiten, für die gezählt wird. Hat die Schicht seit dem Öffnen gewechselt oder andere Zeiten bekommen, wird noch nichts gezählt: Das Formular kommt mit Ihren Werten, der laufenden Schicht und einem Hinweis zurück. Erst ein weiteres **Kontakt zählen** legt den Kontakt an. Solange die Eingabe offen ist, lädt die Seite nach einer Schichtänderung nicht neu; Liste und Zahlen aktualisieren sich weiter.
- **Rückgängig:** Nach einem Strich erscheint für 60 Sekunden eine Leiste mit **Rückgängig** und der Restzeit: am Desktop im Seitenfluss unter der Strichliste, am Handy fest über der unteren Navigation. Sie bezieht sich immer auf Ihren zuletzt gezählten Strich; nach Ablauf verschwindet sie.
- Ein Typ ist nur sichtbar, wenn er für die Strichliste freigegeben ist und Ihre Rolle ihn sowie alle erforderlichen Felder sehen darf. Typen mit anderen Pflichtfeldarten erscheinen nicht in der Strichliste.

**Gezählte Kontakte im Feed.** Strichlisten-Einträge erscheinen pro Stunde als eine aufklappbare Zeile: etwa „18–19 · 15 gezählt · anonym · 12 Kontakt · 3 Spritzentausch · Team“. Auch ein einzelner Strich bildet eine Gruppe. Enter oder Leertaste auf der Zeile öffnet die Anzahl je Typ; **Gezählte Kontakte anzeigen** führt zur Kontaktliste des Tages mit dem Filter „Strichliste“. „+1“ und „Rückgängig“ aktualisieren die Gruppe beim nächsten Feed-Refresh, auch in anderen geöffneten Zeitstrom-Tabs. Die Gruppenzahl umfasst die sichtbaren Strichlisten-Einträge im gewählten Zeitfenster, bei aktivem Dokumentationstyp-Filter nur die dieses Typs. Auch Einträge inzwischen deaktivierter Typen zählen mit; die Gruppenzahl kann deshalb von der Summe der angebotenen Kacheln abweichen. Anonyme Kontakte aus dem Dokumentationsformular bleiben einzelne Zeilen. Das gilt auch mit Kontakt- oder Dokumentationstyp-Filter; offline bleiben lokale Striche einzeln sichtbar.

Die Einträge stehen in einer gemeinsamen Liste mit bündigen Spalten für Zeit, Typ und Person; mobil hat jeder Eintrag zwei Zeilen. Ein zusätzliches Art-Badge kennzeichnet Aktivität, Aufgabe und Hausverbot; Kontakte zeigen ihren Dokumentationstyp ohne „Kontakt“-Badge.

### Datum wechseln

- **Pfeil-Buttons** in der Kopfzeile: zum vorherigen oder nächsten Tag. Heute ist „nächster Tag“ deaktiviert.
- Link **Heute**: erscheint, wenn ein anderer Tag gewählt ist, und springt zurück auf den aktuellen Tag.
- Das Datum erscheint im Format der gewählten Sprache (zum Beispiel „Fr, 23. Oktober“ bzw. „Fri, October 23“).

### Schichtfilter

In der Kopfzeile wählen Sie die Schicht in der Auswahlliste **Schicht**: **Ganzer Tag** oder eine eingerichtete Schicht mit Uhrzeiten (z. B. „Frühdienst", „Spätdienst", „Nachtdienst" — konfigurierbar durch die Administration; eine Nachtschicht trägt `(+1)` hinter der Endzeit). Im Feed aktualisiert der Wechsel Feed und Kennzahlen ohne Seitenwechsel; in der Übergabe öffnet er die Übergabe der Schicht. Beim Öffnen des Zeitstroms wird die Schicht, die zur aktuellen Uhrzeit passt, automatisch vorausgewählt; Nachtschichten mit Mitternachts-Überlappung werden korrekt behandelt.

**Schichtwechsel.** Einträge zählen ab Schichtbeginn bis unmittelbar vor Schichtende. Bei den Standardschichten gehört ein Kontakt um 08:00 Uhr zum Frühdienst, um 16:00 Uhr zum Spätdienst und um 22:00 Uhr zum Nachtdienst. Das gilt auch für die Strichliste, die Übergabe und die Schichtfilter der Ereignis- und Aktivitätenliste.

**Geänderte Schichten.** Ändert die Verwaltung eine Schicht, lädt ein geöffneter Zeitstrom kurz darauf von selbst neu und nennt die neuen Zeiten. Solange im Suchfeld der Kopfzeile Text steht oder das Zahlenformular der Strichliste offen ist, wartet er damit. Wählen Sie in dieser Zeit eine andere Schicht, erscheinen deren Einträge trotzdem.

**Zeitumstellung.** In der Nacht zur Winterzeit gibt es die Stunde ab 02:00 Uhr zweimal. Folgt auf eine Nachtschicht von 20:00 bis 02:45 Uhr direkt die nächste Schicht, wechseln beide beim **zweiten** 02:45 Uhr. Der erste Zeitpunkt gehört noch zur Nachtschicht. Beginnt eine Schicht ohne direkt vorausgehende Schicht in der doppelten Stunde, gilt der erste Zeitpunkt.

In der Nacht zur Sommerzeit fällt die Stunde ab 02:00 Uhr aus. Eine Nachtschicht von 20:00 bis 02:45 Uhr dauert dann wie gewohnt 6 Stunden und 45 Minuten. Die Uhr zeigt beim Wechsel 03:45 Uhr. **Ganzer Tag** umfasst im Frühjahr alle 23 Stunden und im Herbst alle 25 Stunden.

Liegt laut Uhr eine Pause zwischen zwei Schichten, würden sie sich in diesen beiden Nächten manchmal trotzdem überschneiden. Die strittige Zeit gehört dann der beginnenden Schicht: Die vorherige Schicht endet dort, wo die nächste laut Uhr beginnt.

- **Sommerzeit, 29.03.2026:** Auf eine Nachtschicht von 20:00 bis 02:45 Uhr folgt eine Frühschicht ab 03:15 Uhr. Die Nachtschicht endet um 03:15 Uhr statt um 03:45 Uhr und dauert eine halbe Stunde kürzer als gewohnt.
- **Winterzeit, 25.10.2026:** Auf eine Nachtschicht von 20:00 bis 02:15 Uhr folgt eine Frühschicht ab 02:45 Uhr. Die Frühschicht beginnt beim ersten 02:45 Uhr, und dort endet die Nachtschicht. Unter **Tag und Schicht** und im Kopf der Übergabe steht an diesem Tag deshalb 02:45 Uhr als Ende der Nachtschicht, obwohl 02:15 Uhr eingerichtet ist. Das erste 02:10 Uhr gehört zur Nachtschicht, das zweite 02:10 Uhr zur Frühschicht.

Bleibt einer kurzen Schicht in der doppelten Stunde dadurch keine Zeit, entfällt sie an diesem Tag. Das betrifft zum Beispiel eine Schicht von 02:00 bis 02:15 Uhr, die direkt auf eine Nachtschicht folgt, wenn die nächste Schicht um 02:30 Uhr beginnt. Schichten, die sich laut Uhr ohnehin überschneiden, behalten ihre Zeiten.

Auch im Frühjahr kann eine Schicht ausfallen. Beginnt sie in der übersprungenen Stunde, verschiebt sich ihr Beginn an diesem Tag um eine Stunde. Sie entfällt in zwei Fällen:

- **Ihr Ende ist dann schon erreicht.** Eine Schicht von 02:45 bis 03:15 Uhr würde am 29.03.2026 erst um 03:45 Uhr beginnen.
- **Die nächste Schicht hat dann schon begonnen.** Auf eine Schicht von 02:25 bis 02:50 Uhr folgt eine Schicht ab 03:05 Uhr. Die erste würde erst um 03:25 Uhr beginnen.

Eine ausgefallene Schicht enthält an diesem Tag keine Einträge. Unter **Tag und Schicht** und im Kopf der Übergabe hat sie als Beginn und Ende dieselbe Uhrzeit, im ersten Beispiel 03:15–03:15. Kontakte stehen in der Schicht, die zu dieser Zeit wirklich läuft, und unter **Ganzer Tag**.

Die Schichtauswahl in Zeitstrom und Übergabe nennt ebenfalls die Zeiten, die am gewählten Tag gelten. Außerhalb der Zeitumstellung sind das die eingerichteten Zeiten.

**Die doppelte Stunde erfassen.** Ein Kontakt, der wirklich in dieser doppelten Stunde stattgefunden hat, lässt sich mit seiner echten Uhrzeit dokumentieren — Sie müssen nicht auf 01:59 oder 03:00 ausweichen. Tragen Sie den **Zeitpunkt** beim Anlegen wie gewohnt ein (etwa den 25.10.2026 um 02:30) und speichern Sie. Weil es diese Uhrzeit an diesem Tag zweimal gibt, fragt das Formular einmal nach: direkt unter dem Zeitpunkt erscheint das Auswahlfeld **„Welche der beiden Stunden?"** mit den beiden Möglichkeiten **Sommerzeit — erste Stunde (MESZ)** und **Winterzeit — zweite Stunde (MEZ)**. Wählen Sie die zutreffende Stunde und speichern Sie erneut. Das Auswahlfeld erscheint ausschließlich in diesem Grenzfall; an allen anderen Tagen und zu allen anderen Uhrzeiten sehen Sie es nicht.

**Offline-Erfassung.** Bei der doppelten Stunde wählen Sie auch offline die erste oder zweite Stunde. Die Synchronisation übernimmt diese Auswahl. Liegt der Zeitpunkt in der im Frühjahr übersprungenen Stunde, zeigt das Feld einen Hinweis an.

Die beiden Stunden sind für die Anwendung wirklich verschiedene Zeitpunkte, die eine Stunde auseinanderliegen: der Kontakt landet in der Schicht, in der er stattfand, und die Reihenfolge im Zeitstrom stimmt. Angezeigt wird anschließend in beiden Fällen dieselbe Wanduhrzeit (02:30) — der Unterschied steckt im gespeicherten Zeitpunkt, nicht in der Anzeige.

**Beim Bearbeiten** eines Kontakts lässt sich der Zeitpunkt grundsätzlich nicht mehr ändern; er steht dort nur zur Ansicht. Die Auswahl treffen Sie also beim Anlegen. Ist ein Eintrag versehentlich in der falschen Stunde gelandet, legen Sie ihn neu an und lassen den falschen Eintrag löschen ([Kontakt löschen](#kontakt-löschen)).

In der Nacht zur Sommerzeit gibt es die Stunde von 02:00 bis 03:00 dagegen **gar nicht** — dort weist das Formular eine Uhrzeit aus diesem Fenster weiterhin zurück und nennt den Grund. Eine Auswahl gibt es hier nicht: eine Uhrzeit, die es nicht gibt, wird durch keine Angabe real.

Zeigt die Auswahl nicht den laufenden Dienst (anderer Tag oder andere Schicht), steht unter der Kopfzeile ein Hinweis „Du siehst …“: Bei laufender Schicht führt **zum laufenden Dienst** zurück, sonst **zu heute**; bei laufendem Dienst erscheint der Hinweis nicht. Im Feed steht statt einer eigenen Box die Kennzahlenzeile; die vollständige Schichtzusammenfassung enthält die Übergabe.

Screenshots der Übergabe: [Desktop](screenshots/uebergabe.webp) · [Mobil](screenshots/uebergabe-mobil.webp).

#### Übergabenotiz

Öffnen Sie **Übergabe** in der Seitenleiste, auf dem Handy unter **Mehr → Übergabe** oder über die Startseiten-Kachel. Der Menüpunkt und die Kachel erscheinen bei aktiviertem Modul. Die Seite öffnet sich unter `/handover/`. Ältere Links mit `?view=uebergabe` auf `/` oder `/timeline/` gelten nicht mehr: Angemeldet und mit Netzverbindung erhalten Sie „Seite nicht gefunden“ (404). Speichern Sie solche Lesezeichen unter `/handover/` neu. Öffnen Sie aus der Übergabe eine Krise, ein Hausverbot oder eine Aufgabe, führt der Rücklink dort zurück in die Übergabe mit Tag und Schicht. Die Anwendungsbetreuung kann es unter **Verwaltung → Einstellungen → Module** ein- und ausschalten.

Ganz oben in der Übergabe — noch vor den Statistiken — steht die **Übergabenotiz**: ein Freitextfeld für das, was keine Kennzahl abbildet („B war heute sehr belastbar, bitte nachfassen"). Sie sehen dort zwei Blöcke: die Notiz der **zuletzt abgeschlossenen Schicht**, die Sie gerade übernehmen, und darunter das Feld für die **laufende Schicht**, in der Sie selbst arbeiten. Sind für Ihre Einrichtung **keine Schichten** eingerichtet, gilt der Kalendertag als Schicht: oben steht dann die Notiz von **gestern**, darunter das Feld für **heute**.

**Wer darf.** Lesen und schreiben dürfen Fachkraft, Leitung und Anwendungsbetreuung. Die Assistenz sieht die Notiz nicht — auch keinen Hinweis darauf, dass es eine gibt.

**Wie lange bearbeitbar.** Eine Notiz bleibt bis zum **Ende der Folgeschicht** änderbar: Wer im Frühdienst schreibt, kann bis zum Ende des Spätdienstes nachbessern; danach ist der Eintrag schreibgeschützt und trägt den Hinweis, bis wann eine Bearbeitung möglich war. Die Frist steht unter dem Textfeld; es zählt der Moment, in dem gespeichert wird. Vor dem Beginn einer Schicht lässt sich noch keine Notiz anlegen. Eine Schicht, die nicht vor der eigenen beginnt und nicht nach ihr endet, zählt nicht als Folgeschicht: Bei einem Tagdienst von 08:00 bis 20:00 Uhr mit einer Kurzschicht von 10:00 bis 14:00 Uhr bleibt die Notiz des Tagdienstes bis zum Ende der Schicht änderbar, die auf den Tagdienst folgt, ohne weitere Schichten also bis zum Ende des nächsten Tagdienstes. An den Umstellungswochenenden gilt dieselbe Schichtlogik wie oben beschrieben: Es zählt die nächste Schicht, die wirklich stattfindet. Ist als einzige Schicht 02:45 bis 03:15 Uhr eingerichtet, entfällt sie am 29.03.2026; eine Notiz vom 28.03. bleibt deshalb bis zum 30.03. um 03:15 Uhr änderbar. **Die Frist steht mit dem Anlegen fest:** Ändert die Anwendungsbetreuung später die Schichtzeiten oder schaltet eine Schicht ab, öffnet das eine bereits geschlossene Notiz **nicht** wieder — was übergeben wurde, bleibt übergeben.

**Leeres Feld = keine Notiz.** Speichern Sie das Feld leer, wird der Eintrag entfernt — eine leere Notiz soll die Folgeschicht nicht als „nichts zu melden" fehlleiten.

**Wenn zwei gleichzeitig schreiben.** Legen zwei Personen im selben Moment die erste Notiz derselben Schicht an, gewinnt eine von beiden. Steht bei der anderen derselbe Text, passiert nichts weiter. Bei abweichendem Text zeigt die Seite **beide Fassungen**: oben die inzwischen gespeicherte (mit Autor und Zeit), darunter im Textfeld die eigene Eingabe — nichts davon geht verloren. Der Vergleich nennt Name und Datum der Schicht und bleibt auch möglich, wenn sie gerade zu Ende gegangen ist. Sie entscheiden dann: **Meine Eingabe übernehmen und ersetzen** schreibt den eigenen Text und ersetzt damit **genau die angezeigte** Fassung, **Verwerfen** behält die gespeicherte. Überschrieben wird nie stillschweigend — auch dann nicht, wenn sich der Bestand während Ihres Vergleichs noch einmal ändert: In diesem Fall wird nichts gespeichert, sondern die inzwischen aktuelle Fassung erneut zum Abgleich angezeigt, mit Ihrer Eingabe unverändert im Feld. Ist die Bearbeitungsfrist abgelaufen, lässt sich nichts mehr ersetzen.

**Wenn eine Notiz nicht gespeichert wird.** Ist die Frist abgelaufen, hat die Schicht noch nicht begonnen oder ist sie inzwischen abgeschaltet, nennt die Seite den Grund. Ihr Text steht dann unter **Ihre nicht gespeicherte Eingabe** mit Name und Datum der Schicht und lässt sich kopieren. Er geht erst verloren, wenn Sie eine Notiz speichern oder die Seite verlassen; die automatische Aktualisierung lässt ihn stehen, ebenso den Vergleich zweier Fassungen. Wurde die Schicht inzwischen gelöscht, fehlen Name und Datum.

**Wenn beide Notizen angefangen sind.** Speichern Sie eine der beiden Notizen, bleibt ein angefangener Text in der anderen stehen. Gespeichert ist er damit noch nicht: Klicken Sie auch dort auf „Notiz speichern“.

**Rückfrage bei angefangener Eingabe.** Steht in einer Übergabenotiz oder im Zahlenformular der Strichliste etwas, das noch nicht gespeichert ist, fragt die Seite nach, bevor Sie eine andere Schicht wählen, einem Link folgen, neu laden oder die Seite schließen. Beim Neuladen und Schließen stammt der Wortlaut vom Browser; manche Handy-Browser fragen dabei nicht. **Schnell verlassen**, Abmelden und eine abgelaufene Anmeldung fragen nie nach, die Eingabe ist dann weg. Ein Entwurf bleibt nicht auf dem Gerät.

**Bitte keine Klarnamen.** Verwenden Sie dieselben Pseudonyme wie in der übrigen Dokumentation. Die Notiz ist verschlüsselt gespeichert und wird nach der von der Anwendungsbetreuung eingestellten Frist (Vorgabe: 90 Tage) automatisch gelöscht. Sie ist bewusst **nicht** Teil der Auskunft nach Art. 15 und **nicht** durchsuchbar.

Ist ihr Inhalt für ein Verfahren wichtig, dokumentieren Sie ihn innerhalb dieser einstellbaren Frist als Aktenvermerk am zugehörigen Fall; die Übergabenotiz selbst lässt sich nicht durch einen Legal Hold schützen und wird nach Fristablauf endgültig gelöscht.

Jede Änderung an einer Notiz erscheint im Audit-Log — protokolliert werden Schicht und Zeitpunkt, nie der Text selbst.

### Feed filtern

Direkt über dem Feed gibt es Filter-Chips und eine Typauswahl:

- **Filter-Chips**: Alle · Kontakte · Aktivitäten · Aufgaben · Hausverbote
- **Alle Dokumentationstypen**: nur Einträge eines bestimmten Typs (z. B. „Kontakt", „Krisengespräch") — Sie sehen nur die Typen, die Ihre Rolle einsehen darf

Filteränderungen laden nur den Feed neu (HTMX), ohne die ganze Seite zu aktualisieren.

### Hausverbot-Banner

Wenn aktive Hausverbote in Ihrer Einrichtung bestehen, steht ganz vorn in der Kennzahlenzeile die rot markierte Zahl **Hausverbote aktiv**, und direkt darunter erscheint je Hausverbot eine rote Zeile mit Pseudonym sowie, je nach Berechtigung und vorhandenem Inhalt, Grund und „Bis“-Datum. Die Detailzeilen stehen außerhalb der seitlich scrollbaren Kennzahlenzeile und sind zunächst sichtbar.

- **Ausblenden:** Das **×** neben den Zeilen blendet den ganzen Block aus, sobald der Server die Wahl bestätigt hat; ohne Antwort oder bei einer Änderung der Liste in der Zwischenzeit bleiben die Zeilen sichtbar. Die Zahl bleibt rot stehen und ist dann der einzige Hinweis; der Fokus wechselt auf sie.
- **Einblenden:** Ein Klick auf die Zahl blendet die Zeilen wieder ein (und aus). Die Zahl meldet Screenreadern, ob die Details aufgeklappt sind.
- **Gespeichert:** Ihre Wahl gilt für Ihr Benutzerkonto und bleibt nach Neuladen, in neuen Tabs, nach der Abmeldung und auf anderen Geräten erhalten. Gespeichert wird nur ein Prüfwert der ausgeblendeten Liste (ein mit einem Servergeheimnis gebildeter Hash), keine Namen und keine Gründe.
- **Änderung der Liste:** Wird ein Hausverbot angelegt, geändert, abgelaufen oder gelöscht, erscheinen die Zeilen wieder, auch in der geöffneten Seite im Hintergrund. Änderungen, die Ihre Rolle in der Liste nicht sieht (etwa ein Grund, den Sie nicht lesen dürfen, oder Wörter hinter dem angezeigten Auszug des Grundes), blenden nichts ein.
- **Übergabe:** In der Übergabe stehen die Zeilen immer da, ohne **×**.
- **Ohne JavaScript:** **×** und Zahl arbeiten als Formular-Knöpfe und laden die Seite neu.

In der **Personenliste** (`/clients/`) trägt jede Person mit aktivem Hausverbot das rote Badge **Hausverbot** neben dem Pseudonym, in der Tabelle und in der Karte am Handy. Es nennt keinen Grund und folgt derselben Sichtbarkeitsregel wie die roten Zeilen im Zeitstrom.

**Ein Hausverbot anlegen:** Wählen Sie als Dokumentationstyp „Hausverbot“ und ordnen Sie eine Person zu; ohne Person lehnt die Anwendung das Hausverbot ab. „Nur Pseudonym“ genügt als Kontaktstufe. Bereits vorhandene Hausverbote ohne Person bleiben bearbeitbar und lassen sich deaktivieren.

---

<a id="kontakte-liste"></a>

### Ereignisliste

Die **Ereignisliste** (`/events/`) ist die Arbeitsliste für Kontakte über mehrere Tage, zum Beispiel „alle Krisengespräche im letzten Monat“ oder „meine Erfassungen diese Woche“. Der Zeitstrom bleibt die Tagesansicht mit Aktivitäten, Aufgaben und Hausverboten.

Screenshots der Ereignisliste: [Desktop](screenshots/kontakte.webp) · [Mobil](screenshots/kontakte-mobil.webp).

**Öffnen:** Wählen Sie **Ereignisse** im Arbeitsbereich der Seitenleiste, mobil **Mehr → Ereignisse**. Nur auf `/events/` ist dieser Eintrag aktiv; Kontakt-Detailseiten bleiben dem Zeitstrom zugeordnet. Auch die Kontaktzahl in der Kennzahlenzeile des Zeitstroms führt zur Liste: Sie übernimmt den ausgewählten Tag, Dokumentationstyp und die Schicht und zeigt Kontakte **ohne Strichliste**. Die benachbarte Zahl **gezählt (Strichliste)** öffnet die Strichlisten-Kontakte im Live-Fenster.

**Filter kombinieren:** Die Leiste am oberen Rand der Liste (siehe [Aufbau der Listen](#aufbau-der-listen)) zeigt links die Zeitraum-Schnellwahl **Heute | Woche | Monat | Zeitraum** und den Knopf **Filter**. Der Knopf öffnet das Filter-Panel (bei breitem Fenster unter dem Knopf, sonst als Blatt am unteren Rand) und nennt in Klammern die Zahl der aktiven Filter. Solange Filter aktiv sind, steht unter der Leiste je Filter ein Chip; **×** am Chip entfernt genau diesen Filter, **Alle zurücksetzen** öffnet die ungefilterte Liste. Änderungen wirken sofort. Nach Wahl eines Typs erscheinen im Panel dessen zulässige Feldfilter. Beim Öffnen springt der Fokus auf das erste Feld, **Esc** schließt das Panel und gibt den Fokus an den Knopf zurück; ist bei **Person** oder **Fall** eine Trefferliste offen, schließt **Esc** zuerst nur diese. Ohne JavaScript bleibt das Panel aufklappbar und **Filtern** ersetzt das sofortige Filtern. **Person** und **Fall** lassen sich dann nicht wählen; eine Auswahl aus einem Link bleibt beim Filtern erhalten und lässt sich mit **×** am Chip entfernen.

**Tag und Schicht:** Der Knopf **Tag und Schicht** in der Leiste schaltet eine Tagesauswahl ein. Sie zeigt einen Tag mit Pfeilen zum vorherigen und zum nächsten Tag und daneben die Auswahl **Ganzer Tag** oder eine eingerichtete Schicht mit ihren Uhrzeiten; eine Nachtschicht reicht bis in den Folgetag. Die Liste zeigt dann für diese Schicht dieselben Kontakte wie der Zeitstrom. Nennt ein Link oder Lesezeichen kein gültiges Datum, öffnet sich der heutige Tag. Gibt es die Schicht aus dem Link nicht mehr, zeigen Ereignisliste und Zeitstrom den ganzen Tag und weisen darauf hin. **Aus** hebt Tag und Schicht wieder auf; Suche, übrige Filter und Sortierung bleiben erhalten. Die Auswahl funktioniert auch per Tastatur und ohne JavaScript. Der Baustein **Tag und Schicht** der [Startseite](#2a-arbeitszentrale) öffnet die Liste mit eingeschalteter Auswahl.

| Filter | Verwendung |
|---|---|
| **Heute / Woche / Monat** | Schnellwahl für den heutigen Tag, die laufende Woche (Montag bis Sonntag) oder den laufenden Monat; ein zweiter Klick auf die gewählte Schnellwahl hebt sie auf. **Letzter Monat** steht im Panel |
| **Zeitraum, Von / Bis** | Eigene Datumsgrenzen des Kontaktzeitpunkts; ohne Grenzen alle noch vorhandenen Kontakte. Eine Schnellwahl und eigene Grenzen schließen sich aus: Wählen Sie **Zeitraum**, übernehmen Von und Bis die Tage der bisherigen Schnellwahl. Nennt ein älterer Link beides mit abweichenden Daten, gelten die Daten; die Schnellwahl entfällt und der Chip zeigt den Zeitraum |
| **Typ** | Dokumentationstyp, soweit Ihre Rolle ihn sehen darf |
| **Person** | Suchfeld für aktive Personen: einen Teil des Pseudonyms eingeben und einen Treffer anklicken oder mit den Pfeiltasten und Enter wählen. Die Liste zeigt höchstens 30 Treffer; gibt es mehr, bittet ein Hinweis darum, die Suche zu verfeinern. Erst die Wahl eines Treffers ändert den Filter; **×** neben dem Feld oder ein geleertes Feld hebt ihn auf |
| **Fall** | Suchfeld wie bei **Person**, gesucht wird im Falltitel; Filter und Fallanzeige erst ab Fachkraft |
| **Erfasst von / Nur meine** | Kontakte anderer Mitarbeitender oder die eigenen; beide Filter wirken gemeinsam |
| **Schicht** | Das eingerichtete Zeitfenster an jedem Tag des Zeitraums; eine Nachtschicht zählt zum Tag ihres Beginns |
| **Anonym** | Alle, nur anonyme oder nur nicht anonyme Kontakte |
| **Erfassungsweg** | **Ohne Strichliste** zeigt Kontakte, die nicht über die Strichliste entstanden sind, **Nur Strichliste** die darüber gezählten |
| **Feldfilter** | Zuerst den Typ wählen, dann Ja/Nein, Auswahl, Mehrfachauswahl, Zahlenbereich oder Datumsbereich filtern |
| **Nur gültige Hausverbote** | Wie das Banner: Aktiv ist Ja und Bis ist leer oder nicht abgelaufen; nur verfügbar, wenn Sie alle aktiven Hausverbots-Typen sehen dürfen |

**Feldbedingungen:** Verschiedene Felder gelten zusammen (**UND**); mehrere ausgewählte Werte desselben Felds gelten alternativ (**ODER**). Zahlen- und Datumsgrenzen sind einschließlich. **Nein** umfasst auch `null` und einen fehlenden Schlüssel. **Nicht ausgefüllt** bei Auswahl, Mehrfachauswahl, Zahl und Datum umfasst fehlende Werte, `null`, `""` und `[]`; es kann mit Optionen oder einem Bereich kombiniert werden. Angeboten werden nur aktive, dem gewählten Typ zugeordnete, unverschlüsselte Felder innerhalb Ihrer Rollenstufe, für die **Als Feldfilter anbieten** eingeschaltet ist. Text- und Dateifelder sind nicht filterbar; deaktivierte Auswahloptionen bleiben für alte Einträge auswählbar. Ein Typwechsel oder das Entfernen des Typ-Chips entfernt dessen Feldbedingungen. Chips zeigen aktive Bedingungen und lassen sich einzeln entfernen. Ohne JavaScript zuerst den Typ mit **Filtern** übernehmen, dann die Felder wählen und erneut **Filtern**.

Unter **Ausschließen** lassen sich Optionen weglassen. „Ohne Option“ schließt auch Einträge mit leerem Feld ein. Um nur ausgefüllte Felder zu sehen, schließen Sie **nicht ausgefüllt** bzw. **ohne Datum** aus. Das funktioniert auch in der Personen- und Fallliste sowie innerhalb eines gewählten Kontakt-Typs. Die Ereignisliste bietet zusätzlich **Dokumentationstyp ausschließen** und **Erfassendes Konto ausschließen**.

**Hausverbote:** **Aktiv: Ja** prüft nur den Feldwert und zeigt auch abgelaufene Hausverbote. **Nur gültige Hausverbote** prüft zusätzlich das Enddatum wie das Banner. Der Schalter und der Link im Hausverbotsblock des Zeitstroms fehlen, wenn kein aktiver Hausverbots-Typ besteht oder Ihre Rolle nicht alle aktiven Hausverbots-Typen sehen darf; die Stufen einzelner Hausverbotsfelder sind für diese Freigabe nicht maßgeblich.

Das Suchfeld der Kopfzeile durchsucht auf dieser Seite die Ereignisliste: Die Liste filtert sich während der Eingabe, und der Begriff steht als Chip **Suche: …** bei den aktiven Filtern. Ein zweites Suchfeld in der Liste gibt es nicht. Der Suchraum entspricht der globalen Suche (#1862, [ADR-043](adr/043-suchraum-volltextsuche.md)): Der Ereignis-Suchtext enthält nur unverschlüsselte Felder mit wirksamer Sensibilität **Normal**. Verschlüsselte, erhöht oder hoch eingestufte Feldwerte, Falltitel und Dateiinhalte werden nicht durchsucht. Die Vorschläge der globalen Suche öffnen sich hier erst über **Überall suchen ↓** oder die Pfeil-nach-unten-Taste (siehe [Suche](#6-suche)). Kontakte von Personen im Papierkorb sind bei einer Suchbegriffsabfrage ausgeschlossen. **Alle zurücksetzen** öffnet wieder die ungefilterte Liste und leert auch den Suchbegriff.

**Sichtbarkeit:** Assistenz, Fachkraft, Leitung und Anwendungsbetreuung sehen Kontakte der eigenen Einrichtung, auch Erfassungen anderer Mitarbeitender, mit derselben Sensibilitätsgrenze wie im Zeitstrom: Assistenz nur **Normal**, Fachkraft bis **Erhöht**, Leitung und Anwendungsbetreuung auch **Hoch**. Gelöschte Kontakte und Kontakte im Papierkorb fehlen. Die Systemadministration hat keinen Zugang zu dieser Arbeitsliste.

**Ergebnisse:** In der Standardreihenfolge stehen die neuesten Kontakte zuerst, mit 25 Einträgen je Seite. Neben der Überschrift steht die Gesamtzahl der Filtertreffer; sie aktualisiert sich beim Filtern. Tagesköpfe nennen das sprachabhängige Kurzdatum (zum Beispiel „Fr, 23. Okt“ auf Deutsch, „Fri, Oct 23“ auf Englisch) und die Zahl aller Filtertreffer dieses Tages, auch wenn der Tag auf mehreren Seiten erscheint. Maßgeblich ist der lokale Kalendertag des Kontaktzeitpunkts in der Zeitzone der Anwendung, nicht der Beginn einer Nachtschicht. In dieser Standardansicht zeigt die Zeitspalte nur die Uhrzeit. Daneben stehen Typ, Person beziehungsweise „Anonym“, Vorschauangaben, ab Fachkraft der Fall sowie „Erfasst von“; auf breiten Bildschirmen benennt eine Kopfzeile die Spalten, auf schmaleren bleiben die Einträge zweizeilig. Klicken Sie auf die Zeile oder fokussieren Sie ihren Zeilenknopf und drücken Sie Enter beziehungsweise die Leertaste, um die Angaben auf- und zuzuklappen. Sie sehen dieselben rollenberechtigten Feldwerte wie im Zeitstrom. Die **ID** links vor dem Ereignis öffnet die Detailansicht; zeigt die Liste Auswahlkästchen für Sammelaktionen, steht sie auf Smartphones unter dem Kästchen neben der zweiten Zeile. Auf mittleren Breiten steht „Erfasst von“ in der zweiten Zeile unter der Person; auf Smartphones ist der Name nicht sichtbar, Screenreader lesen ihn aber mit dem Zeilenknopf vor, auch in einer sortierten Liste. Bei einer Aufbewahrungssperre beginnen die Angaben mit dem kurzen Hinweis „Legal Hold“, dahinter folgen die Vorschauangaben. Bei eigener Spaltenauswahl behalten die Angaben Ihre Reihenfolge und erscheinen in Schrift und Markierung des Zeitstroms. Die Filter stehen in der Adresse und bleiben beim Teilen, Seitenwechsel und mit der Zurück-/Vorwärts-Taste erhalten, einschließlich der Formularwerte.

Die Liste bietet keinen Export; Exportmöglichkeiten bleiben im Bereich [Statistik und Export](#7-statistik-und-export). Persönliche Spalten, gespeicherte Filter und erlaubte Sammelaktionen beschreibt [Persönliche Listenansichten](#2b-persönliche-listenansichten). Kontakt-Feldfilter allein erzeugen keinen Zugriffs-Audit. Werden jedoch gewählte dynamische Personen- oder Fallspalten ausgegeben, gilt deren gesondertes Sammel-Audit; beim Öffnen einer Detailansicht gelten deren Zugriffsregeln.

### Aktivitätenliste

Die **Aktivitätenliste** (`/activities/`) zeigt die Aktivitäten des Zeitstroms über mehrere Tage. Sie öffnen sie über **Aktivitäten** in der Seitenleiste, mobil über **Mehr → Aktivitäten**, oder im Zeitstrom mit dem Filter **Aktivitäten** über **Zur Aktivitätenliste**; dann übernimmt die Liste den Tag und eine gewählte Schicht. Die Leiste filtert nach **Aktion**, **Objekttyp**, Zeitraum (**Von** / **Bis**) und **Schicht**; das Suchfeld der Kopfzeile findet Aktivitäten nach Pseudonym der Person oder Name des ausführenden Kontos. Wie in der Ereignisliste schaltet **Tag und Schicht** die Tagesauswahl mit Pfeilen und Schichtauswahl ein; die Liste zeigt dann für diese Schicht dieselben Aktivitäten wie der Zeitstrom, und **Aus** hebt die Auswahl wieder auf.

Die neuesten Aktivitäten stehen zuerst, auf Seiten verteilt. Ein Klick auf die **Beschreibung** klappt die Details in derselben Zeile auf, auch per Tastatur und ohne JavaScript; **Zum Objekt** öffnet den betroffenen Eintrag, wenn Sie ihn öffnen dürfen. Sie sehen dieselben Aktivitäten wie im Zeitstrom; die Assistenz sieht keine Aktivitäten zu Fällen und Meilensteinen.

## 2a. Arbeitszentrale

Bei der Anmeldung ohne direktes Ziel öffnet sich unter `/` die Übersicht Ihrer Rolle. Im Menü finden Sie die Übersicht oberhalb des Zeitstroms; auch das Logo führt dorthin. Die Adresse `/start/` zeigt dieselbe Seite.

- **Fachkraft, Assistenz und Anwendungsbetreuung** öffnen die **Startseite** (`/`). Im Rollenstandard stehen dort zuerst **Kennzahlen**, **Strichliste** und direkt darunter der **Feed** mit den jüngsten Einträgen; danach folgen weitere Bausteine wie Schnellvorlagen, Übergabe und Aufgaben. Die Anwendungsbetreuung erreicht ihre Verwaltungsübersicht über den Baustein **Verwaltung**.
- **Leitung** öffnet die **Arbeitszentrale** (`/`).
- **Systemadministration** öffnet den **Systembereich** (`/system/`).

Über **Startseite anpassen** wählen und ordnen Sie die Bausteine Ihrer Rolle. Die Einstellung gehört zu Ihrem Konto und gilt in der jeweiligen Einrichtung. **Rollenstandard wiederherstellen** setzt sie zurück.

Die Startseite bietet Bausteine für Wiedervorlagen, zuletzt von Ihnen bearbeitete Einträge und Schnellvorlagen. Für jeden Bereich gibt es einen eigenen Schnellvorlagen-Baustein: **Schnellvorlagen Kontakte** ab Assistenz, **Schnellvorlagen Personen**, **Schnellvorlagen Fälle**, **Schnellvorlagen Episoden** und **Schnellvorlagen Aufgaben** ab Fachkraft sowie **Schnellvorlagen Artikel** für Leitung und Anwendungsbetreuung. Jeder Baustein zeigt nur die Vorlagen, die Sie auch im jeweiligen Anlageformular nutzen dürfen. Ein Klick öffnet das Formular vorbelegt; eine Episodenvorlage fragt zuerst nach dem offenen Fall, zu dem die Episode gehört. Gibt es für einen Bereich keine Vorlage, steht im Baustein ein Link zum Anlageformular, bei Episoden zum Fallbereich.

Der Baustein **Tag und Schicht** führt zu Zeitstrom, Ereignissen und Aktivitäten eines bestimmten Tages und einer Schicht. Mit den Pfeilen wechseln Sie den Tag, die Auswahl daneben bietet **Ganzer Tag** und die eingerichteten Schichten mit ihren Uhrzeiten. Die Links **Zeitstrom**, **Ereignisse** und **Aktivitäten** öffnen dann genau diesen Tag und diese Schicht; alle drei zeigen für dieselbe Schicht dieselben Einträge. Den Baustein blenden Sie unter **Startseite anpassen** ein.

In den Details einer gespeicherten Ansicht oder eines gespeicherten Filters können Sie einen direkten Einstieg auf der Startseite anheften. Die Startseite zeigt bis zu zehn angeheftete Ansichten. Ist eine Ansicht nicht mehr nutzbar, führt ihr Einstieg zu den Details der Ansicht, wo Sie sie anpassen oder lösen können.

Aktive **Hausverbote** stehen als rote Zahl ganz vorn in den **Kennzahlen**; sie folgt Änderungen auch auf der geöffneten Seite. Ein Klick auf die Zahl klappt die Einzelheiten auf und wieder zu. Haben Sie sie zugeklappt, blendet eine Änderung der sichtbaren Hausverbote sie wieder ein. Der Baustein **Hausverbote** zeigt die Einzelheiten von Anfang an; Sie blenden ihn unter **Startseite anpassen** ein. Ohne die Bausteine **Kennzahlen** und **Hausverbote** steht die rote Zahl über den übrigen Bausteinen.

**Leitung** — Titel „Leitungs-Arbeitszentrale", DSGVO-Workflows, Retention und Statistik:

- **Löschanträge** — ausstehende Anträge (führt zur Löschantrags-Liste)
- **Löschvorschläge** — ausstehende Retention-Vorschläge (führt zum Retention-Dashboard)
- **Statistik** — Monat/Jahr des letzten Statistik-Snapshots

Daneben steht **Speicher** mit der aktuellen Belegung, dem Kontingent und einem Link zur Seite **Dateien**.

---

## 2b. Persönliche Listenansichten

### Aufbau der Listen

Personen, Kontakte, Fälle und die Feldvorlagen-Übersicht stehen in demselben Tabellenrahmen. Am oberen Rand liegt **eine Leiste**: links die Schnellfilter der Liste (Personen: **Kontaktstufe** und **Altersgruppe**; Fälle: **Status**; Kontakte: Zeitraum; Feldvorlagen: Feldtyp und Status) und der Knopf **Filter** mit der Zahl der aktiven Filter, rechts der Name eines geladenen Filters oder einer geladenen Ansicht und das Menü **Ansichten**. Die Feldvorlagen-Übersicht hat kein Filter-Panel. Solange Filter aktiv sind, steht bei Personen, Kontakten und Fällen unter der Leiste eine Zeile mit entfernbaren Chips und **Alle zurücksetzen**. Das Suchfeld der Kopfzeile filtert die Liste direkt (siehe [Suche](#6-suche)).

Unter den Einträgen nennt die Fußzeile den angezeigten Bereich, zum Beispiel „1–25 von 40 Einträgen“, auch bei nur einer Seite; bei mehreren Seiten stehen dort die Seitenlinks. Personen, Kontakte und Fälle zeigen die Gesamtzahl zusätzlich neben der Überschrift, zum Beispiel „40 Personen“ oder „12 Fälle“.

Während die Liste neu lädt, bleiben die bisherigen Zeilen abgeblendet stehen, und neben der Überschrift steht „Liste wird aktualisiert …“. Schlägt das Laden fehl, erscheint über der Tabelle der Hinweis „Die Liste konnte nicht aktualisiert werden. Angezeigt wird der letzte Stand.“ mit **Erneut versuchen**.

Auch die übrigen Tabellen, etwa Audit-Log, Dateien, Papierkorb und Statistik, verwenden diesen Rahmen; auf dem Smartphone wird dort jede Zeile zu einer Karte mit beschrifteten Angaben.

In Personen, Kontakten, Fällen, Feldvorlagen, Dokumentationstypen, **Schnellvorlagen**, Audit-Log, Datenimport, **Zugänge**, **Redaktion** und **Dateien** öffnet die **ID** den Eintrag; Titel, Pseudonyme und Namen stehen als Text in der Zeile. Die ID nennt die ersten acht Zeichen der Kennung, die vollständige Kennung erscheint beim Überfahren mit der Maus; in **Zugänge** ist sie eine laufende Nummer. Screenreader lesen die gekürzte ID zusammen mit dem Eintrag vor, zum Beispiel mit dem Pseudonym oder „Kontakt vom …“. In **Dateien** öffnet die ID die Person, den Fall oder das Ereignis, dem die Datei zugeordnet ist; der Download bleibt eine eigene Schaltfläche. In den Papierkörben und den Tabellen der Systemadministration ist die ID kein Link.

**Zurück zur Ausgangsseite:** Öffnen Sie einen Eintrag von der Startseite (unter `/` oder `/start/`), aus einer Liste, einer Detailseite, der Suche, dem Wissen, der Hilfe oder einer Übersicht in Datenschutz, Statistik, Verwaltung oder Systembereich, führt der Rücklink oben auf der Seite dorthin zurück, mit den Filtern der Ausgangsseite. Ist sie der vorige Eintrag im Browserverlauf, kehren Sie auch an die bisherige Scrollposition zurück. Kommen Sie aus einem Formular oder von außerhalb, führt der Rücklink zum festen Ziel der Seite, nach dem Speichern eines Kontakts etwa zum Zeitstrom.

### Die gesamte Trefferliste sortieren

Personen, Kontakte, Fälle und die Feldvorlagen-Übersicht sortieren Sie über die **Spaltenüberschriften**, in drei Schritten: Der erste Klick auf eine sortierbare Überschrift sortiert aufsteigend, der zweite absteigend, der dritte stellt die **Standardreihenfolge** der Liste wieder her. Bei schmalem Fenster und auf dem Smartphone sortieren Sie nicht über die Überschriften; dort steht in der Leiste das Auswahlfeld **Sortierung** mit Spalte, Richtung und **Standardreihenfolge**. Ohne JavaScript erscheint neben diesem Auswahlfeld der Knopf **Sortieren**. Die Sortierung gilt für alle Filtertreffer vor der Aufteilung auf Seiten. Filter und ausgewählte persönliche Ansicht bleiben erhalten; ein Wechsel der Sortierung beginnt auf der ersten Seite.

Pseudonyme sortiert die Anwendung wie ein Wörterbuch nach deutschen Regeln: Groß- und Kleinschreibung stehen beieinander, Umlaute beim Grundbuchstaben (ä wie a, ß wie ss), Zahlen nach ihrem Wert („Stern-2“ vor „Stern-10“). Das gilt für Personenliste, Personensuche und Personenauswahl, online und offline gleich; die Spalte „Person“ in der Kontakt- und Fallliste und die Liste unter **Datenschutz → Betroffenenrechte** folgen noch der bisherigen Reihenfolge, in der Großbuchstaben vor Kleinbuchstaben und Umlaute hinter „z“ stehen.

Es wird jeweils nach **einer Spalte** sortiert. Auch die **ID** ist in allen vier Listen sortierbar. Fehlende oder nicht anwendbare Werte stehen in beiden Richtungen zuletzt; bei gleichen Werten bleibt die Reihenfolge stabil. Lesbare Text-, Zahlen-, Datums-, Ja/Nein- und einfache Auswahlfelder sind sortierbar, soweit sie angeboten werden. Verschlüsselte Felder, Uhrzeitfelder, Dateien, Mehrfachauswahl und Verwendungsübersichten oder -zahlen sind nicht sortierbar und entsprechend beschriftet. Die Sortierung gibt keine zusätzlichen Leserechte. In der Ereignisliste entfallen bei ausdrücklich gewählter Sortierung die Tagesgruppen; Datum und Uhrzeit bleiben am Kontakt sichtbar.

### Filter speichern und wiederverwenden

Personen, Kontakte, Fälle und die Feldvorlagen-Übersicht haben rechts in der Leiste das Menü **Ansichten**; die Feldvorlagen bleiben der Anwendungsbetreuung vorbehalten. Das Menü enthält die gespeicherten Einträge zum Laden sowie **Filter speichern**, **Ansicht speichern**, **Spalten anpassen** und **Verwalten**. Auf dem Smartphone öffnet es als Blatt am unteren Rand; **Esc** schließt es und gibt den Fokus an den Knopf zurück. Stellen Sie zuerst die Bedingungen in der Liste ein, wählen Sie **Ansichten → Filter speichern** und vergeben Sie einen Namen. Dieser Filter speichert nur Bedingungen. Ein Freitext-Suchbegriff wird nicht mitgespeichert; entfernen Sie ihn vor dem Speichern. Der Filter gehört nur Ihrem Konto, Ihrer Einrichtung und dieser Listenart. Er wird weder als Startfilter noch im Hintergrund angewendet.

Ist eine gewählte Bedingung beim Speichern nicht mehr verfügbar, etwa weil eine Person gelöscht oder das Modul **Fälle** ausgeschaltet wurde, wird nichts gespeichert. Die Meldung nennt die Art jeder fehlenden Bedingung, zum Beispiel „Person“ oder „Fall“, aber weder Namen noch Grund. Name und übrige Bedingungen bleiben im Formular; speichern Sie erneut, gilt der Filter ohne die fehlenden Bedingungen. Bei Ansichten ist es ebenso; fehlt einer geladenen Ansicht zugleich eine Spalte, nennt die Meldung auch sie. Können Sie die Spalte nicht mehr wählen, etwa weil Ihre Rolle das Feld nicht mehr sieht, steht dort nur „Spalte“.

Wählen Sie im Menü **Ansichten** einen gespeicherten Eintrag, um ihn ausdrücklich zu laden; unter jedem Namen steht, was er enthält: **Filter · nur die Bedingungen** oder **Ansicht · Bedingungen, Spalten und Sortierung**. Der Name des geladenen Eintrags steht danach neben dem Menü. Nach Änderungen steht dort **· geändert**, und der Knopf **Änderungen speichern** erscheint. Er führt zur Prüfung vor dem Überschreiben; **Als neuen Filter speichern** erhält die bisherige Fassung. **Verwalten** öffnet die Seite **Gespeicherte Filter und Ansichten**: Die Übersicht nennt unter jedem Eintrag, was er enthält. Die Detailseite zeigt Art (Filter oder Ansicht), Bedingungen und bei Ansichten Spalten und Sortierung; sie bietet **Umbenennen**, **Kopieren** und **Filter löschen**. Löschen entfernt nur die Definition, keine fachlichen Datensätze. **Alle zurücksetzen** hebt die Auswahl und aktuellen Bedingungen auf. Wurde der Eintrag inzwischen an anderer Stelle geändert, wird Ihre Änderung nicht gespeichert: Ein Hinweis zeigt den aktuellen Stand und bietet **Aktuellen Filter laden** beziehungsweise **Aktuelle Ansicht laden**. Alle Schritte funktionieren ohne JavaScript.

Relative Zeiträume wie **Diese Woche** werden bei jedem Laden neu berechnet; ausdrücklich eingegebene Datumsgrenzen bleiben fest. Namen und Bedingungen werden serverseitig verschlüsselt gespeichert, nicht im Browser oder Offline-Bestand. Eine geteilte Listenadresse kann weiterhin Filterwerte enthalten, gewährt aber keinen Zugriff auf die persönliche Definition.

Wurde ein Typ oder Feld entfernt, deaktiviert oder für Ihre Rolle gesperrt oder wurde ein Auswahlwert entfernt, wird der **gesamte gespeicherte Filter nicht ausgeführt**. Die Verwaltung zeigt nur noch verfügbare Bedingungen. Entfernen Sie nicht verfügbare Bedingungen ausdrücklich und prüfen Sie den verbleibenden Filter vor erneutem Speichern. Verborgene Feldnamen und Werte werden nicht offengelegt. Deaktivierte Auswahloptionen sind als Filterwerte zulässig. Ungültige Parameter gewöhnlicher, nicht gespeicherter Filteradressen werden verworfen.

### Benannte Ansichten mit Bedingungen, Spalten und Sortierung

**Ansichten → Ansicht speichern** sichert zusätzlich zur aktuellen Filterung die gewählten **Spalten in Ausgabereihenfolge und die Sortierung** unter einem Namen. Diese persönlichen Ansichten stehen in allen vier Listen im Menü **Ansichten** und tragen die Zeile **Ansicht · Bedingungen, Spalten und Sortierung**. Bereits gespeicherte Filter bleiben reine Filter und werden nicht umgewandelt. Auch Ansichten speichern keine Freitextsuche und gehören nur Ihrem Konto.

Öffnen Sie **Ansichten → Verwalten**, wählen Sie eine Gesamtansicht und klicken Sie auf **Als Standardansicht festlegen**. Beim nächsten Aufruf über das Menü öffnet sich diese Ansicht mit ihren Bedingungen, Spalten und ihrer Sortierung. Ein Link mit eigenen Bedingungen hat Vorrang. **Alle zurücksetzen** zeigt die ungefilterte Liste. **Standardansicht entfernen** nimmt die Festlegung für künftige Aufrufe zurück.

Laden Sie eine Ansicht ausdrücklich, um ihre Bedingungen, Spalten und Sortierung gemeinsam zu übernehmen. Änderungen an einem dieser Bestandteile markieren sie als **geändert**. Über **Änderungen speichern** prüfen Sie den neuen Stand; **Ansicht überschreiben** ersetzt ausdrücklich die gespeicherte Fassung, **Als neue Ansicht speichern** erhält sie. **Verwalten** bietet **Umbenennen**, **Kopieren** und **Ansicht löschen**. Das Laden oder Bearbeiten einer benannten Ansicht verändert weder Ihre allgemeine persönliche Spaltenauswahl noch andere gespeicherte Ansichten.

Mit aktiver benannter Ansicht übernimmt **Speichern** in **Spalten anpassen** zunächst nur deren Spaltenentwurf. Kehren Sie zur Liste zurück und speichern Sie die benannte Ansicht anschließend ausdrücklich über **Änderungen speichern**. Erneutes Laden der gespeicherten Ansicht verwirft diesen Entwurf. Ein Entwurf ist noch keine dauerhaft gespeicherte Ansicht.

Vor dem Laden und Speichern werden Bedingungen, Feldart und -zuordnung, Spalten, Sortierung sowie Einrichtung und Rolle erneut geprüft. Ist ein Bestandteil nicht mehr verfügbar, wird die **gesamte gespeicherte Ansicht nicht ausgeführt**. **Nicht verfügbare Angaben entfernen und bearbeiten** bietet eine ausdrückliche Reparatur an: Prüfen Sie die verbleibenden Bedingungen und Spalten; eine weiterhin zulässige Sortierung bleibt erhalten. Erst erneutes Speichern ändert die Definition. Bei zwischenzeitlich geänderter Revision oder veraltetem Spaltenentwurf laden Sie den gespeicherten Stand erneut, statt fremde Änderungen still zu überschreiben.

### Spalten und mobile Angaben wählen

**Ansichten → Spalten anpassen** steht an Kontakte-, Personen- und Falllisten sowie in der Feldvorlagen-Übersicht und öffnet die Seite **Ansicht anpassen**. Die Seite sagt oben, ob Sie Ihre Standardspalten für diese Liste oder die Spalten einer geladenen Ansicht bearbeiten. Unter **Angaben hinzufügen** steht eine durchsuchbare, nach Quelle, Dokumentationstyp und Feldgruppe gegliederte Liste; jede Angabe hat einen eigenen Knopf **Hinzufügen**, und eine Statuszeile nennt die Zahl der verfügbaren Angaben. Gewählte Angaben verschieben Sie mit **Nach oben/Nach unten** oder entfernen sie. Ohne aktive benannte Ansicht übernimmt **Speichern** die Reihenfolge für Ihr Konto, diese Einrichtung und Listenart; **Standard wiederherstellen** stellt die ursprüngliche Ausgabe her. Die Auswahl bleibt beim Filtern und Blättern erhalten und funktioniert auch ohne JavaScript. Mobil erscheinen dieselben gewählten Angaben mit Beschriftung. Der Zugang zum Eintrag und notwendige Hinweise zu Verarbeitungssperren, Hausverboten, laufenden Vorgängen und Offline-Mitnahme bleiben erhalten.

Mit **Eintrag öffnen** legen Sie für jede geeignete Spalte fest, ob ihre Werte den Eintrag öffnen. In der Redaktion heißt die Option **Artikel öffnen**. Mehrere Spalten lassen sich gleichzeitig verlinken. Fehlt in einer Zeile ein verlinkter Wert, führt **Öffnen** unter **Aktionen** zum Eintrag. Die Linkauswahl gehört zu Ihren Standardspalten oder zur benannten Ansicht und lässt sich mit **Standard wiederherstellen** zurücksetzen.

Personen- und Falllisten bieten die Grundangabe **Erstellt von** allen Rollen, die die Liste sehen. In Dateien, Datenimport und den Papierkörben für Personen und Fälle können Sie über **Spalten anpassen** auch **Erstellt von** wählen. Im Datenimport ist die Spalte zunächst eingeblendet, in den übrigen Listen ausgeblendet. Sie nennt den Anzeigenamen, sonst Vor- und Nachnamen, sonst den Benutzernamen; in Personen und Fällen sortiert die Spalte in derselben Reihenfolge. Gehört das Konto zu einer anderen Einrichtung, steht dort **Nicht verfügbar**; ohne Konto, etwa nach dessen Löschung, steht dort **Nicht angegeben**. Dieselbe Regel gilt für **Erstellt von** im Importlauf und für **Gelöscht von** in den Papierkörben.

Dynamische Felder können für **alle passenden Typen** oder **nur einen bestimmten Typ** gewählt werden. Entscheidend ist immer die tatsächliche Feldzuordnung des Eintrags. Kontakte bieten außerdem Angaben ihrer direkt verknüpften Person und, ab Fachkraft, ihres direkt verknüpften Falls; Fälle bieten Angaben ihrer Person und den Namen der fallverantwortlichen Fachkraft. Es gibt keine automatische Verbindung Kontakt → Fall → Person. Anonyme Kontakte rekonstruieren keine Person. Die Feldvorlagen-Übersicht bietet Verwendungszahlen und höchstens fünf lesbare Typnamen mit einem Hinweis auf weitere.

Verknüpfte Angaben sind als **aktuell** gekennzeichnet: Sie zeigen den heutigen Stand auch neben älteren Kontakten. **Nicht angegeben** bedeutet leer, **Nicht zutreffend** einen unpassenden Typ oder fehlenden direkten Bezug, **Nicht verfügbar** ein entferntes oder nicht lesbares Ziel und **Eingeschränkt** einen gesperrten Feldwert. **0** und **Nein** bleiben echte Werte. Lesbare verschlüsselte Felder dürfen angezeigt werden; dadurch werden sie nicht filterbar oder durchsuchbar. Rollen- und Feldsichtbarkeit werden bei jeder Ausgabe erneut geprüft, auch bei älteren gespeicherten Spalten.

Werden dynamische Personen- oder Fallwerte ausgegeben, entsteht einmal je Listenausgabe ein `LIST_COLUMN_READ`-Eintrag mit Quellen, Spaltenkennungen und Anzahl betroffener Datensätze, ohne Zellwerte oder Personen-/Fallkennungen. Reine Grundspalten und leere dynamische Zellen erzeugen diesen Eintrag nicht. Reine gespeicherte Filter enthalten keine Spalten; benannte Ansichten übernehmen sie ausdrücklich. Exportspalten ändern sich dadurch nicht. Eine Sortierung nach dynamischen Personen-/Fallwerten erzeugt bei Treffern zusätzlich ein wertfreies Sammel-Audit für die gesamte gefilterte Trefferliste, auch wenn die sortierende Spalte nicht ausgegeben wird; die Ausgabe protokolliert weiterhin nur tatsächlich gelieferte Werte.

### Mehrere Einträge bearbeiten

Kontakte, Personen, Fälle und Löschanträge bieten erlaubte **Sammelaktionen**. Markieren Sie Zeilen der **aktuellen Seite**. **Alle auf dieser Seite auswählen** ist ein Kontrollkästchen im Tabellenkopf; bei Kontakten, Löschanträgen und auf dem Smartphone steht es als Zeile über den Einträgen. Sobald mindestens eine Zeile markiert ist, erscheint die Auswahlleiste mit der Zahl der ausgewählten Einträge, **Auswahl aufheben**, dem Hinweis „Gilt für diese Seite. Vor der Ausführung folgt eine Prüfseite.“, der Aktionsauswahl und **Auswahl prüfen**. Am Desktop tritt sie an die Stelle der Leiste über der Liste; auf dem Smartphone liegt sie als Blatt am unteren Rand, und die Leiste bleibt sichtbar. Bei Löschanträgen bleibt die Leiste auch am Desktop stehen, bei Kontakten auf mittleren Breiten das Auswahlfeld **Sortierung**. Sortieren hebt die Auswahl auf; die Auswahlleiste weist darauf hin. Wählen Sie die Aktion und prüfen Sie die Vorschau. Es gibt keine Auswahl aller Treffer über mehrere Seiten. Filter-, Seitenwechsel und neu geladene Listen verwerfen die Auswahl; sie wird nicht im Browser gespeichert. Einzelne Zeilen, Vorschau und Bestätigung funktionieren ohne JavaScript; Seitenauswahl und Live-Zähler benötigen JavaScript.

| Liste | Aktion | Berechtigung |
|---|---|---|
| Personen | Löschanträge stellen | Fachkraft, Leitung, Anwendungsbetreuung |
| Kontakte | Löschen oder Löschanträge stellen | Fachkraft nur für eigene Kontakte; Leitung und Anwendungsbetreuung auch für andere |
| Fälle | Fallverantwortliche Fachkraft ändern oder entfernen | Fachkraft, Leitung, Anwendungsbetreuung; Ziel ist eine aktive Fachkraft, Leitung oder Anwendungsbetreuung derselben Einrichtung |
| Fälle | Schließen oder wiedereröffnen | Leitung und Anwendungsbetreuung |
| Löschanträge | Genehmigen oder ablehnen | Recht **Löschbestätigung**, weiterhin Vier-Augen-Prinzip |

Die Vorschau nennt die Wirkung je Eintrag. **Kontakte mit Personen der Stufe „Mit Zusatzangaben“** benötigen einen Löschantrag; andere zulässig löschbare Kontakte werden **unwiderruflich einschließlich Nutzdaten und Anhängen gelöscht**. Geben Sie für Löschaktionen eine Begründung an und bestätigen Sie erst nach Prüfung. Für die Fallverantwortung wählen Sie eine Fachkraft oder ausdrücklich **— Niemand —**; ohne Auswahl ändert sich nichts. Personen werden hier immer per Antrag behandelt. Genehmigte Personen-/Falllöschungen führen zunächst in den bestehenden Papierkorb; die endgültige Löschung folgt den geltenden Fristen und Sperren. Ein aktiver Legal Hold sperrt das Verschieben in den Papierkorb und das endgültige Löschen. Ein Löschantrag lässt sich stellen, genehmigt werden kann er erst nach Aufhebung des Holds.

Eigene Löschanträge, Zusammenführungen und Herabstufungen müssen getrennt beziehungsweise von einer anderen berechtigten Person geprüft werden. Die Bestätigung gilt höchstens 15 Minuten und nur für den geprüften Stand. Geänderte, gesperrte oder nicht mehr verfügbare Einträge werden nicht blind bearbeitet. Das Ergebnis nennt **ausgeführt**, **bereits erledigt** oder den Fehler je Zeile: Erfolgreiche Aktionen bleiben bestehen, auch wenn andere Zeilen scheitern. **Eintrag einzeln prüfen** hilft bei abgewiesenen Zeilen; **Zurück zur Liste** kehrt zur Liste zurück. Bestehende Rollen-, Verarbeitungssperr-, Lösch- und Auditregeln gelten für jedes Objekt weiterhin.

## 2c. Wissensdatenbank

Unter **Wissen** lesen alle Rollen ab Assistenz die veröffentlichten Artikel der Einrichtung, soweit ihre Rolle die Sensibilitätsstufe des Artikeltyps umfasst. Leitung und Anwendungsbetreuung schreiben, veröffentlichen und archivieren Artikel unter **Wissen → Redaktion**.

Die Übersicht gruppiert die Artikel nach Kategorie. Die Kategorieauswahl über den Artikeln grenzt sie auf eine Kategorie ein, **Alle Kategorien** hebt die Eingrenzung auf. Die Kategorie wirkt zusammen mit der Suche in der Kopfzeile; **Suche zurücksetzen** behält die gewählte Kategorie. Ohne JavaScript übernimmt **Filtern** die Auswahl.

### Tabellen in Artikeln

Artikel werden in Markdown geschrieben. Eine Tabelle besteht aus einer Kopfzeile, einer Trennzeile und den Datenzeilen; Spalten trennen Sie mit `|`. Doppelpunkte in der Trennzeile richten eine Spalte aus: `:--` links, `:-:` zentriert, `--:` rechts. Leere Zellen bleiben leer. Ist eine Tabelle breiter als der Artikel, lässt sie sich innerhalb des Artikels waagerecht scrollen, auch mit der Tastatur, nachdem Sie die Tabelle mit **Tab** angesteuert haben. Der private Notizblock im Profil zeigt Tabellen nicht an; dort bleibt die Eingabe Text.

### Artikeltypen und Zusatzfelder

Hat die Einrichtung mehrere Artikeltypen, wählen Sie beim Anlegen eines Artikels zuerst den **Dokumentationstyp**. Ist in den Einstellungen ein Standard für Wissensartikel festgelegt, ist er vorausgewählt; **Artikel anlegen** aus einer nach Typ gefilterten Redaktion übernimmt diesen Typ. Eine Schnellvorlage bringt ihren eigenen Typ mit, auch wenn die Redaktion nach einem anderen Typ gefiltert war. Die Auswahl bleibt änderbar. Danach erscheinen die Zusatzfelder dieses Typs unter den Feldern für Titel, Kategorie und Inhalt; ohne JavaScript lädt **Zusatzfelder laden** sie. Speichern Sie, bevor die Felder des gewählten Typs geladen sind, lädt die Anwendung zuerst diese Felder und speichert noch nicht. Ohne gewählten Typ speichert sie ebenfalls nicht, auch wenn während des Schreibens ein zweiter Artikeltyp hinzugekommen ist; Ihre Eingaben bleiben im Formular. Solange kein Typ gewählt ist, steht im Editor „Bitte zuerst einen Dokumentationstyp wählen. Danach lässt sich der Artikel speichern.“, und die Knöpfe zum Speichern sind gesperrt. Wechseln Sie den Typ, bleiben Titel, Kategorie, Inhalt und gemeinsame Zusatzfelder erhalten. Würden Eingaben in Zusatzfeldern wegfallen, nennt die Anwendung sie und fragt nach: **Typ beibehalten** behält Typ und Eingaben, **Typ wechseln** verwirft die genannten Felder (siehe [Dokumentationstyp wechseln](#dokumentationstyp-wechseln)). Ohne JavaScript stellt die Anwendung dieselbe Rückfrage nach **Zusatzfelder laden** oder beim Speichern. Ein gespeicherter Artikel behält seinen Typ; der Editor nennt ihn unter den Knöpfen als **Dokumentationstyp**. Über den Feldern erklärt ein Hinweis, dass veröffentlichte Artikel für Mitarbeitende der Einrichtung sichtbar sind, deren Rolle die Sensibilitätsstufe des Dokumentationstyps umfasst. Der Artikeltyp kann Zusatzfelder in Gruppen ordnen und einzelne Felder nur unter Bedingungen zeigen. In der Leseansicht stehen ausgefüllte Zusatzfelder unter dem Inhalt, in derselben Reihenfolge und mit denselben Gruppen wie im Formular; leere Felder und ein nicht angehaktes Ja/Nein-Feld erscheinen dort nicht.

### Redaktion: Filter, Ansichten und Sammelaktionen

**Wissen → Redaktion** filtert nach Status, Kategorie und Dokumentationstyp. Im Panel **Filter** stehen **Zuletzt geändert am** als Schnellwahl oder mit eigenen Datumsgrenzen und die Feldfilter der Artikeltypen. Ohne Typauswahl bietet das Panel die filterbaren Zusatzfelder aller Artikeltypen an; eine Bedingung trifft dann die Artikel aller Typen, die alle gewählten Felder führen. Eine Typauswahl begrenzt die Feldfilter auf diesen Typ. Wechseln Sie den Typ oder entfernen Sie seinen Chip, entfallen die Feldbedingungen. Über das Menü **Ansichten** speichern Sie Filter und Ansichten mit Spalten, auch **Erstellt von**, und Sortierung wie in den anderen Listen (siehe [Persönliche Listenansichten](#2b-persönliche-listenansichten)).

Einen gespeicherten Filter mit Bedingungen holen Sie in seinen Details mit **Filter anheften** als Knopf in die Leiste der Redaktion; ein Klick lädt ihn, **Anheftung lösen** nimmt ihn wieder heraus. Markierte Artikel der aktuellen Seite lassen sich nach der Prüfseite gemeinsam archivieren oder reaktivieren (siehe [Mehrere Einträge bearbeiten](#mehrere-einträge-bearbeiten)).

Die **Artikelstatistik** der Redaktion zählt Artikel mit aktiver Aufbewahrungssperre nicht mit, so wie Übersicht und Redaktion sie ausblenden. Nach Aufhebung der Sperre zählen sie wieder; dieselbe Auswertung kann deshalb vorher und nachher verschiedene Zahlen zeigen.

Unter **Kennzahl** wählen Sie statt der **Anzahl Artikel** ein Zahlenfeld der Artikeltypen, etwa eine Erstellungsdauer in Minuten. Zur Wahl stehen die Zahlenfelder mit dem Haken **Als Feldfilter anbieten**, jedes Feld einmal; ein neues Feld erscheint von selbst, und wer den Haken entfernt, nimmt das Feld aus Statistik und Listenfiltern zugleich. Die Seite zeigt dann Summe, Durchschnitt und die Zahl der Artikel mit Wert, in den Aufschlüsselungen zusätzlich Summe und Durchschnitt je Zeile und im Zeitverlauf die Summe je Zeitraum. Der Wert stammt aus der aktuell veröffentlichten Fassung, die Zuordnung zu Tag, Kategorie und damit zur Zeile bleibt die der Erstveröffentlichung; eine spätere Korrektur des Werts ändert deshalb auch zurückliegende Zeiträume, ein Wechsel der Kategorie verschiebt die Zeile nicht. Der Durchschnitt rechnet nur über Artikel mit Wert: Ein Artikel ohne Wert oder mit einem Wert, der keine Zahl ist, zählt als „ohne Wert“ und nicht als 0, eine eingetragene 0 ist dagegen ein Wert. Passt die Kennzahl nicht zum gewählten Dokumentationstyp, zeigt die Seite „0 von N“ Artikeln mit Wert. Die Seite rechnet keine Einheiten um; die Einheit steht im Namen des Felds. Werte zeigt sie auf eine Nachkommastelle gerundet; ist das Ergebnis ganzzahlig, steht es ohne Nachkommastelle da.

Die Aufschlüsselung **Nach Autor/in** steht immer auf der Seite, auch bei der Anzahl Artikel, und nennt die Person, die den Artikel angelegt hat. Gelöschte Konten und Konten, die nicht zur Einrichtung gehören, erscheinen zusammen als „—“. Wie die ganze Seite ist sie Leitung und Anwendungsbetreuung vorbehalten.

## 3. Kontakt dokumentieren (Event erstellen)

Ein **Event** ist ein einzelner dokumentierter Kontakt – z. B. ein Beratungsgespräch, eine Spritzentauschausgabe oder ein anonymer Besuch.

### Einen Kontakt dokumentieren

Bei aktivem Modul **Zeitbudget** übernimmt ein neuer Kontakt die Einstellung **Abrechenbar** aus seinem Dokumentationstyp. Sie können die Auswahl beim Erfassen oder Bearbeiten ändern. In der Fallakte steht der abrechenbare Anteil unter **Davon abrechenbar**. Das Zeitbudget zählt alle erfassten Kontaktminuten.

1. Wählen Sie in der Sidebar unter **Neu erstellen** direkt **Ereignis** (oder navigieren Sie zu `/events/new/`). Mobil nutzen Sie die bevorzugte Schnellaktion oder öffnen die weiteren Aktionen daneben.
2. **Dokumentationstyp wählen:** Wählen Sie aus der Liste den passenden Typ (z. B. „Kontakt", „Krisengespräch", „Spritzentausch"). Die verfügbaren Typen sind von Ihrer Einrichtung konfiguriert.
3. **Felder ausfüllen:** Nach der Typauswahl werden die zugehörigen Eingabefelder geladen. Füllen Sie alle relevanten Felder aus.
4. **Zeitpunkt:** Das Feld „Zeitpunkt" ist automatisch auf die aktuelle Uhrzeit gesetzt. Sie können es anpassen, wenn Sie einen Kontakt nachträglich erfassen.
5. **Person zuordnen (optional):**
   - Für einen **anonymen Kontakt** (ohne Pseudonym): Lassen Sie das Personen-Feld leer. Ohne zugeordnete Person wird der Kontakt anonym gespeichert.
   - Für eine **Person mit Pseudonym**: Beginnen Sie im Personen-Feld mit der Eingabe des Pseudonyms. Es erscheint eine Vorschlagsliste – wählen Sie die passende Person aus.
   - Wenn die Person noch nicht erfasst ist, legen Sie sie zuerst unter **Personen** an (siehe [Abschnitt 4](#4-personen-verwalten)).
6. Klicken Sie auf **Speichern**.

Sie werden zur Detailansicht des neu erstellten Eintrags weitergeleitet. Eine Erfolgsmeldung bestätigt die Speicherung.

> **Tipp:** Wenn Sie von der Detailseite der Person aus einen Kontakt erfassen, ist die Person bereits vorausgefüllt.

### Dokumentationstyp wechseln

Beim Anlegen eines Kontakts, einer Person, eines Falls, einer Episode, einer Aufgabe oder eines Artikels können Sie den Dokumentationstyp wechseln, ohne Ihre Eingaben zu verlieren. Feste Angaben wie Zeitpunkt, Person oder Titel bleiben stehen, ebenso Zusatzfelder, die auch der neue Typ führt.

Würden Eingaben in Zusatzfeldern wegfallen, öffnet sich vor dem Wechsel der Dialog **Dokumentationstyp wechseln?** und nennt alle betroffenen Felder. Als Eingabe zählen auch Werte, die eine Schnellvorlage eingetragen hat oder die nach **Speichern & nächster Kontakt** schon im neuen Formular stehen. **Typ beibehalten** oder **Esc** lässt Typ und Eingaben unverändert, **Typ wechseln** übernimmt den neuen Typ und verwirft die genannten Felder. Danach liegt der Fokus wieder auf der Typauswahl.

Während die Felder des neuen Typs laden, steht dort „Zusatzfelder werden geladen …“, und das Formular speichert noch nicht; auf den Anlegen-Seiten für Person, Fall, Episode, Aufgabe und Artikel ist der Speichern-Knopf so lange gesperrt und verweist auf diesen Hinweis. Nach dem Laden, auch nach einem Fehler, ist er wieder frei. Schlägt das Laden fehl, bleiben die bisherigen Felder stehen, und die Meldung „Die Zusatzfelder konnten nicht geladen werden.“ bietet **Erneut versuchen** an. Der Dialog setzt JavaScript voraus; bei Artikeln stellt die Anwendung die Rückfrage auch ohne JavaScript. Die Offline-Erfassung bietet den Dialog nicht. Für den Typwechsel an einer gespeicherten Person oder einem gespeicherten Fall gilt die Rückfrage aus [Dateianhänge](#dateianhänge).

### Ein Feld entfällt, während das Formular offen ist

Schaltet die Anwendungsbetreuung ein Zusatzfeld ab, ersetzt es oder sperrt es für Ihre Rolle, während Sie einen Kontakt, eine Person, einen Fall, eine Episode oder eine Aufgabe ausfüllen, speichert **Speichern** noch nichts (#3386). Das Formular erscheint erneut mit Ihren Eingaben, und darüber steht **Diese Felder stehen nicht mehr zur Verfügung:** mit den Feldnamen. Übertragen Sie die Angabe bei Bedarf in ein anderes Feld, setzen Sie für jedes genannte Feld das Häkchen **Ohne diesen Wert speichern** und speichern Sie erneut. Ein früher gespeicherter Wert des Felds bleibt dabei erhalten. Steht das Feld inzwischen wieder zur Verfügung, speichert das Formular ohne Häkchen auch die Angabe.

- **Feld geleert:** Haben Sie einen gespeicherten Wert gelöscht und das Feld ist inzwischen abgeschaltet, fragt das Formular genauso nach. Der gespeicherte Wert bleibt in diesem Fall stehen.
- **Feld gesperrt:** Dürfen Sie das Feld nicht mehr sehen, zeigt das Formular Ihre Eingabe nicht noch einmal an. Haben Sie ein gesperrtes Feld geleert, erscheint kein Hinweis.
- **Datei gewählt:** Der Hinweis nennt den Dateinamen. Eine Datei müssen Sie erneut auswählen, wenn sie an anderer Stelle abgelegt werden soll.
- **Entwurf wiederhergestellt:** Enthält der Entwurf eines Kontakts eine Angabe, für die es kein Feld mehr gibt, nennt eine Zeile über dem Formular den technischen Namen des Felds. Die Angabe selbst zeigt die Rückfrage beim Speichern.
- **Abrechenbar:** Ist das Modul Zeitbudget inzwischen ausgeschaltet, gilt dasselbe für das Kennzeichen **Abrechenbar**.

### Dauer mit der Stoppuhr messen

Hat Ihre Einrichtung am Feld **Dauer** die Stoppuhr eingeschaltet, stehen beim Anlegen eines Kontakts unter dem Feld **Start**, **Pause**, **Stopp** und **Zurücksetzen**.

1. Drücken Sie zu Beginn des Gesprächs **Start**. Die Stoppuhr zeigt die laufende Zeit und seit wann sie läuft.
2. Mit **Pause** und **Fortsetzen** unterbrechen Sie die Messung.
3. **Stopp** trägt die Dauer in ganzen Minuten in das Feld ein. Sie können die Zahl danach von Hand ändern.

- **Speichern stoppt mit:** Speichern Sie, während die Stoppuhr noch läuft oder pausiert ist, wird die gemessene Dauer eingetragen. Haben Sie während der Messung selbst eine Zahl eingetippt, bleibt Ihre Zahl stehen.
- **Die Messung läuft weiter**, wenn Sie die Seite wechseln oder neu laden, das Gerät sperren oder die Verbindung abbricht. Öffnen Sie das Formular erneut, ist sie wieder da. **Zurücksetzen** verwirft sie.
- **Die Messung gehört zu Ihrem Konto.** Abmelden, „Schnell verlassen“ und der Wechsel zu einem anderen Konto beenden sie.
- Beim **Bearbeiten** eines gespeicherten Kontakts und in der **Strichliste** gibt es keine Stoppuhr.

### Schnell-Vorlagen (Quick-Templates)

Wenn die Anwendungsbetreuung für wiederkehrende Muster **Schnell-Vorlagen** eingerichtet hat (z. B. „Beratungsgespräch 30 Min", „Standard-Check-in"), erscheinen sie oben im Anlageformular für Kontakte, Personen, Fälle, Episoden, Aufgaben und Wissensartikel. Auf der [Startseite](#2a-arbeitszentrale) lässt sich für jeden dieser Bereiche ein eigener Schnellvorlagen-Baustein einblenden.

- **Klick auf eine Vorlage** öffnet das Formular mit dem passenden Dokumentationstyp und den hinterlegten Werten.
- **Alle Felder bleiben bearbeitbar** — die Vorlage liefert nur Vorbelegungen, keine Sperre.
- **Ihre Eingaben bleiben erhalten:** Haben Sie im Formular schon etwas eingegeben, öffnet eine weitere Vorlage einen neuen Tab; das bisherige Formular bleibt unverändert. Ohne JavaScript öffnen Vorlagen immer einen neuen Tab.
- **Rollen-Filter:** Sie sehen nur Vorlagen, deren Dokumentationstyp Sie laut Ihrer Rolle einsehen dürfen. Assistenzen sehen daher keine Vorlagen für erhöhte/hohe Sensitivität. Vorlagen für Kontakte gibt es ab Assistenz, für Personen, Fälle, Episoden und Aufgaben ab Fachkraft, für Wissensartikel für Leitung und Anwendungsbetreuung.
- **Selbstheilend:** Wurde nach Anlage einer Vorlage eine Auswahl-Option deaktiviert, wird der betroffene Wert beim Anwenden stillschweigend verworfen — Sie wählen dann einfach einen aktuell gültigen Wert.

> **Hinweis:** Die Anwendungsbetreuung pflegt die Vorlagen unter **Verwaltung → Schnellvorlagen**. Wenn Sie feststellen, dass Sie dasselbe Dokumentationsmuster immer wieder tippen, bitten Sie sie, eine Schnell-Vorlage dafür zu hinterlegen.

### Dateianhänge

Dateifelder erscheinen, wenn Ihre Einrichtung das Modul **Dateien** aktiviert hat. Ist es ausgeschaltet, zeigt der Datensatz bei gespeicherten Anhängen „Datei (Modul ausgeschaltet)“.

An jedes Ereignis kann eine Datei angehängt werden – z. B. ein eingescanntes Formular, ein Foto eines Dokuments oder ein PDF.

> **Auch an Personen und Fällen:** Datei-Felder sind nicht mehr auf Ereignisse beschränkt. Hat Ihre Administration ein Datei-Feld an einem **Personen-** oder **Fall-Typ** hinterlegt, erscheint es im Formular der Person bzw. des Falls und funktioniert dort genauso wie hier beschrieben — Hochladen, Ersetzen mit Vorversionen, Herunterladen aus der Detailansicht. Zwei Unterschiede: **Fall-Dateien** sehen und laden nur Fachkräfte, Leitungen und Administration (Assistenzen haben keinen Zugriff auf Fälle), und Dateien an Person oder Fall werden **zusammen mit der Person gelöscht** — sie haben keine eigene Aufbewahrungsfrist.

- **Hochladen:** Im Kontakt-Formular gibt es ein Feld für den Datei-Upload. Wählen Sie eine Datei von Ihrem Gerät aus und speichern Sie das Ereignis wie gewohnt. An Person und Fall läuft es identisch: Datei im Formular wählen, Datensatz speichern.
- **Virenscan:** Vor dem Speichern wird jede Datei automatisch durch einen Virenscanner (ClamAV) geprüft. Infizierte Dateien werden abgelehnt — Sie erhalten eine Fehlermeldung und das Ereignis wird nicht gespeichert.
- **Verschlüsselung:** Alle Anhänge werden verschlüsselt gespeichert (Fernet, AES-128-CBC mit HMAC-SHA256). Die Schlüssel liegen im installationsweiten Schlüsselring `ENCRYPTION_KEYS`, gemeinsam für alle Einrichtungen; jede Einrichtung hat also keinen eigenen Schlüsselring. Das bedeutet: Die Datei ist auf dem Server nicht im Klartext lesbar, sondern nur über Anlaufstelle selbst abrufbar.
- **Bild-Metadaten werden entfernt:** Bei Bildern (JPG, PNG, WebP, TIFF — nicht bei GIF und BMP) werden beim Hochladen die eingebetteten Metadaten gelöscht — vor allem der **GPS-Aufnahmeort** (bei Handyfotos oft der Wohn- oder Aufenthaltsort der betroffenen Person), außerdem Gerätemodell, Aufnahmezeit und das eingebettete Vorschaubild, das den unbeschnittenen Originalausschnitt zeigen kann. Das Bild selbst bleibt unverändert sichtbar, hochkant aufgenommene Fotos bleiben hochkant. Bei PDF- und Office-Dateien passiert das **nicht** — dort kann der Name der bearbeitenden Person in den Dokumenteigenschaften stehen bleiben.
- **Bildgrenzen:** Rasterbilder dürfen standardmäßig insgesamt höchstens 40 Millionen Pixel über alle Frames/Seiten und maximal 100 Frames/Seiten haben; zusätzlich muss eine konservative Bildpufferschätzung innerhalb von 256 MiB bleiben. Größere Bilder werden mit einer Meldung abgewiesen, kleine Mehrseitenbilder bleiben erlaubt. GIF-Metadaten bleiben weiterhin erhalten. WebP, PNG/APNG, GIF und ICO werden schon vor dem Bildöffnen anhand ihrer Header geprüft. Zugelassene SVG-Dateien werden unverändert gespeichert und nicht rasterisiert. Die Prüfungen garantieren keine Obergrenze für den gesamten Encoder-RAM.
- **Maximale Größe:** Standardmäßig sind **bis zu 10 MiB pro Datei** erlaubt. Ihre Anwendungsbetreuung kann diesen Wert bis zur installationsweiten Betreibergrenze `FILE_VAULT_MAX_UPLOAD_BYTES` anpassen (Vorgabe: 50 MiB). Es gilt das strengere der beiden Limits.
- **Unterstützte Formate:** PDF, Office-Dokumente und Bilder. Die genaue, für Ihre Einrichtung erlaubte Liste erfragen Sie bitte bei Ihrer Administration.
- **Herunterladen:** Öffnen Sie die Detailansicht des Ereignisses (bzw. der Person oder des Falls) und klicken Sie auf den Datei-Link. Die Datei wird beim Abruf automatisch entschlüsselt und im Browser ausgeliefert.
- **Ersetzen (mit Versionshistorie):** Beim Bearbeiten können Sie die bestehende Datei durch eine neue ersetzen. Die alte Datei wird **nicht** gelöscht — sie bleibt als **Vorversion** erhalten und ist in der Detailansicht über ein aufklappbares Akkordeon weiterhin herunterladbar. Vorversionen werden erst beim vollständigen Löschen des Datensatzes entfernt. Das gilt an Ereignis, Person und Fall gleichermaßen.
- **Entfernen:** Im Formular lässt sich eine hinterlegte Datei abwählen. Sie verschwindet aus der Detailansicht und ist nicht mehr herunterladbar; die Versionskette bleibt für die Nachvollziehbarkeit bestehen, bis der Datensatz selbst gelöscht wird. Die Datei liegt weiterhin verschlüsselt auf dem Server und wird in einer Auskunft nach Art. 15 DSGVO als „entfernt am …" ausgewiesen. Das ist **keine Sackgasse**: Eine entfernte Datei lässt sich später weiterhin endgültig löschen (siehe unten und [Abschnitt 3a](#endgültig-löschen)).
- **Endgültig löschen:** Für den Irrtumsfall — falsche Datei, falsche Person — gibt es zusätzlich das ersatzlose Löschen. Es vernichtet die verschlüsselte Datei samt aller Vorversionen physisch. Das ist **unwiderruflich** und deshalb Leitungen und der Administration vorbehalten. Der Einstieg steht an **zwei** Stellen: direkt an der Datei in der Detailansicht des Ereignisses, der Person oder des Falls (Link „endgültig löschen" neben dem Dateinamen) und in der [Dateien-Übersicht](#3a-dateien-übersicht).

> **Typwechsel verwirft Werte *und* Dateien:** Wechseln Sie an einer Person oder einem Fall den Dokumentationstyp — oder entfernen ihn („— Kein Typ —") —, gelten die Zusatzfelder des alten Typs nicht mehr. Eine Rückfrage vor dem Speichern nennt beides: wie viele **Feldwerte** verworfen werden **und** wie viele hinterlegte **Dateien** entfernt werden. „Abbrechen" lässt alles unverändert stehen; erst „OK" führt es aus.

> **Offline-Hinweis:** Ereignisse mit Datei-Anhängen können aktuell **nicht offline** gespeichert werden. Wenn Sie offline arbeiten, erscheint beim Anhängen einer Datei ein deutlicher Hinweis. Siehe [Abschnitt 8](#8-pwa-installieren-und-offline-arbeiten).

> **Zentrale Dateiübersicht:** Alle Dateianhänge Ihrer Einrichtung lassen sich über die **Dateien-Seite** in einer Liste durchsuchen und filtern — siehe [Abschnitt 3a: Dateien-Übersicht](#3a-dateien-übersicht).

### Kontakt bearbeiten

1. Öffnen Sie das Ereignis (über den Zeitstrom oder die Chronik der Person).
2. Klicken Sie auf **Bearbeiten**.
3. Ändern Sie die gewünschten Felder und klicken Sie auf **Speichern**.

> **Hinweis:** Bearbeitungen werden in der Änderungshistorie des Ereignisses protokolliert. Frühere Versionen bleiben im Verlauf sichtbar. Auch verschlüsselte Vorher-Werte werden dort im Klartext angezeigt, wenn Ihre Rolle das Feld sehen darf; höher eingestufte Felder bleiben als „[Eingeschränkt]“ geschützt.

> **Gleichzeitige Bearbeitung:** Bei einem Versionskonflikt wird nichts gespeichert. Solange Sie den Datensatz und die Felder weiterhin bearbeiten dürfen, stehen Ihre eigenen Eingaben im Formular; der Abschnitt „Aktueller Stand“ zeigt die zulässigen Serverwerte und markiert Abweichungen. Prüfen oder kopieren Sie die Eingaben und speichern Sie erst dann bewusst erneut: Ihre Formularwerte ersetzen dabei die entsprechenden Serverwerte. Auch nach Speicher- oder Uploadfehlern bleiben weiterhin zulässige Texte im Formular. Dateien müssen Sie erneut auswählen (#2539).

> **Feld erst später verfügbar** (#3374): Bietet das Formular beim Öffnen ein Feld nicht an, etwa weil es deaktiviert oder für Ihre Rolle gesperrt war, bleibt dessen gespeicherter Wert beim Speichern erhalten, auch wenn das Feld inzwischen wieder verfügbar ist. Leeren können Sie nur Felder, die im Formular stehen. Das gilt ebenso für Aufgaben, Episoden, Personen, Fälle und Wissensartikel.

### Kontakt löschen

1. Öffnen Sie das Ereignis.
2. Klicken Sie auf **Löschen**.
3. Geben Sie eine Begründung ein.
4. Bestätigen Sie die Löschung.

> **Wichtig:** Wenn der Kontakt einer **Person der Kontaktstufe „Mit Zusatzangaben"** zugeordnet ist, wird kein sofortiges Löschen durchgeführt. Stattdessen wird automatisch ein **Löschantrag** gestellt, der von einer zweiten Person mit dem Recht „Löschbestätigung“ genehmigt werden muss (4-Augen-Prinzip). Sie erhalten eine entsprechende Rückmeldung.

---

## 3a. Dateien-Übersicht

Die Dateien-Übersicht ist verfügbar, wenn Ihre Einrichtung das Modul **Dateien** aktiviert hat. Nach dem Wiedereinschalten können Sie die noch gespeicherten Dateien wieder öffnen.

Die **Dateien-Seite** (`/attachments/`, Sidebar-Eintrag **Dateien**) zeigt alle Anhänge Ihrer Einrichtung in einer durchsuchbaren Liste — ohne vorher den jeweiligen Datensatz öffnen zu müssen. Sie umfasst Dateien an **Ereignissen, Personen und Fällen**.

### Zugriff

- **Sidebar-Navigation → Dateien**
- Verfügbar für Assistenzen, Fachkräfte, Leitungen und Administratoren.

### Sichtbarkeit

Sie sehen nur Dateien, deren Datensatz (Ereignis, Person oder Fall) **und** dessen Feld Ihre Sensitivitätsrolle erreicht:

- Felder mit „hoher" Sensitivität bleiben für Fachkräfte einer niedrigeren Stufe verborgen — gleiches Gate wie in der Detailansicht.
- Anhänge gelöschter Ereignisse, Personen und Fälle sind nicht enthalten; ebenso wenig Dateien, die Sie im Formular wieder entfernt haben.
- **Assistenzen sehen keine Dateien an Fällen** — Fälle sind für sie generell nicht sichtbar, ihre Dateien folgerichtig auch nicht.
- Facility-Scoping: Sie sehen ausschließlich Dateien Ihrer eigenen Einrichtung.

### Spalte „Zugeordnet zu"

Jede Zeile weist aus, **woran** die Datei hängt: **Ereignis**, **Person** oder **Fall**. Der Eintrag ist verlinkt und führt direkt auf die zugehörige Detailseite (bei Fällen nur für Rollen, die Fälle sehen dürfen).

### Filter

Drei Filter oberhalb der Tabelle:

- **Dokumentationstyp** — nur Anhänge zu Datensätzen eines bestimmten Typs (z. B. „Beratungsgespräch", „Aufnahmebogen"). Angeboten werden nur Typen, die Sie laut Ihrer Rolle einsehen dürfen.
- **Personen** — alle Anhänge zu einem bestimmten Pseudonym. Der Filter greift über **alle drei** Wege, auf denen eine Datei zu einer Person gehört: über ihr Ereignis, direkt an der Person und über einen ihrer Fälle.
- **Dateityp** — Auswahl eines Formats (PDF, JPEG, PNG, GIF, WebP, TIFF, BMP, SVG, HEIC, DOCX, XLSX, PPTX, ODT, ODS, ODP, DOC, XLS, TXT, CSV oder ZIP), maßgeblich ist der Typ, den der Browser beim Hochladen gemeldet hat, nicht der erkannte Inhalt. Ein Freitextfeld dafür gibt es nicht.

Die Filter sind kombinierbar und aktualisieren die Liste via HTMX ohne kompletten Seitenreload.

### Suche im Dateinamen

Über der Tabelle steht ein eigenes Suchfeld mit der Schaltfläche **Dateiname suchen**. Wie gesucht wird, hängt davon ab, worauf die Liste eingegrenzt ist:

- **Auf eine Person, einen Fall oder ein Ereignis eingegrenzt** (Feld **Person-ID** oder der Link zu den Dateien auf der Detailseite): Ein **Teil des Dateinamens** genügt.
- **Ohne diese Eingrenzung**, also in der ganzen Einrichtung: Gefunden wird nur der **vollständige Dateiname** mit Endung. Der Filter **Dokumentationstyp** ändert daran nichts.

Groß- und Kleinschreibung spielt keine Rolle. Treffer und Trefferzahl umfassen nur Dateien, die Sie nach den Regeln unter [Sichtbarkeit](#sichtbarkeit) auch in der Liste sehen. Verglichen wird der Name der aktuellen Version, nicht der von Vorversionen. In der Ansicht **Entfernte Dateien** (Leitung und Administration) durchsucht die Suche die entfernten Dateien. Die gewählten Filter und die Sortierung der Liste gelten auch für die Treffer.

Umfasst die Auswahl mehr als 5.000 Dateien, sucht die Anwendung nicht, sondern bittet Sie, die Liste einzugrenzen. Je Konto sind höchstens 120 Suchanfragen pro Stunde möglich; das Blättern in den Treffern zählt mit.

Dateinamen können Angaben zu Personen enthalten. Der Suchbegriff erscheint deshalb nicht in der Adresszeile und wird weder in gespeicherten Filtern noch im Audit-Log festgehalten. Der Rücklink **Dateien** führt zur Liste mit denselben Filtern zurück.

### Herunterladen

Jede Zeile zeigt den Originaldateinamen. Ein Klick darauf liefert die entschlüsselte Datei — exakt wie in der Detailansicht des Ereignisses, der Person oder des Falls. Downloads werden im Audit-Log protokolliert.

### Verschlüsselung

Alle Dateien liegen auf dem Server verschlüsselt (Fernet, AES-128-CBC mit HMAC-SHA256). Entschlüsselt wird erst beim Download-Request im Django-Prozess; direkt auf die Festplatte zugreifende Admins sehen nur die verschlüsselten Binärdaten.

### Vorversionen

Ersetzte Dateien bleiben als Vorversionen erhalten (siehe [Abschnitt 3 – Dateianhänge](#dateianhänge)). Die Dateien-Übersicht zeigt aktuell nur die jeweils aktuelle Version eines Eintrags; Vorversionen sind über den Eintrag in der Detailseite des Ereignisses, der Person oder des Falls einsehbar.

### Endgültig löschen

Neben dem Download trägt jede Zeile für **Leitungen und Administration** ein Papierkorb-Symbol: **endgültig löschen**. Denselben Einstieg gibt es direkt an der Datei in der Detailansicht des Ereignisses, der Person oder des Falls. Gedacht ist er für den Irrtum — eine Datei, die nie hätte hochgeladen werden dürfen (falsche Person, falsche Datei, Klarname im Dokument).

- Der Klick führt zunächst auf eine **Bestätigungsseite**. Sie benennt den Datensatz, um den es geht: Dateiname, Größe, zugeordneter Datensatz **mit Person-ID**, Dokumentationstyp, Hochladezeitpunkt und die Zahl der betroffenen Versionen. Prüfen Sie diese Angaben — zwei gleichnamige Dateien an zwei Personen unterscheiden sich sonst durch nichts.
- Bestätigt wird die verschlüsselte Datei **samt allen Vorversionen vom Datenträger entfernt**. **In der Anwendung** gibt es danach keinen Papierkorb und keine Wiederherstellung — auch nicht durch die Administration.
- **Sicherungskopien sind davon nicht erfasst.** Führt Ihre Einrichtung ein Medien-Backup, bleibt die verschlüsselte Datei dort bis zum Ablauf der Backup-Aufbewahrung erhalten und ließe sich über eine Wiederherstellung des Gesamtstands zurückholen. Wenn eine betroffene Person auf vollständiger Löschung besteht, sagen Sie ihr das nicht anders zu und wenden Sie sich zusätzlich an Ihre Administration.
- **Aufbewahrungssperre (Legal Hold):** Steht der Datensatz oder die zugehörige Person unter einem aktiven Legal Hold, ist die Schaltfläche gesperrt und die Bestätigungsseite nennt den Grund. Beweissicherungspflichtige Dateien lassen sich nicht vernichten. Der abgewiesene Versuch wird protokolliert.
- Der Vorgang wird im Audit-Log protokolliert — **ohne** den Dateinamen im Klartext, aber mit Datensatzbezug und Zeitpunkt. In einer Auskunft nach Art. 15 DSGVO erscheint er dort als „Anhang gelöscht"; die Datei selbst wird danach nicht mehr als gespeichert ausgewiesen, weil sie es nicht mehr ist.

**Bereits entfernte Dateien.** Wer eine Datei zuerst nur über die Checkbox „Entfernen" aus der Dokumentation genommen hat, findet sie in der normalen Übersicht nicht mehr — sie liegt aber weiterhin verschlüsselt auf dem Server. Leitungen und Administration blenden diese Dateien über **„Entfernte Dateien anzeigen"** oberhalb der Tabelle ein und können sie von dort aus endgültig löschen.

> **Wann besser nur entfernen?** Wenn die Datei fachlich einmal richtig war und nur nicht mehr in der laufenden Dokumentation stehen soll, gehört sie über das Bearbeiten-Formular **entfernt** (siehe [Abschnitt 3 – Dateianhänge](#dateianhänge)). Sie verschwindet dann aus der Oberfläche, bleibt aber nachweisbar — und der Weg zum endgültigen Löschen bleibt über „Entfernte Dateien anzeigen" offen.

---

## 4. Personen verwalten

Personen sollen in Anlaufstelle unter Pseudonymen erfasst werden. Das Pseudonym ist der primäre Identifikator; die Anwendung kann Klarnamen technisch nicht verhindern.

**Ohne Modul Personen (Anonymbetrieb).** Schaltet die Anwendungsbetreuung das Modul **Personen** aus, entstehen nur noch anonyme Kontakte: Das Kontaktformular hat kein Personenfeld und weist auf die anonyme Erfassung hin. Personenliste, Personenakten und Fälle sind dann nicht erreichbar. Gespeicherte Personen bleiben erhalten; sie und ihre Kontakte und Aufgaben sind bis zum Wiedereinschalten auch in Zeitstrom, Ereignisliste, Suche und Übergabe ausgeblendet. Anfragen betroffener Personen bearbeiten Leitung und Anwendungsbetreuung in dieser Zeit unter **Datenschutz → Betroffenenrechte** (siehe [Admin-Handbuch § 7.6](admin-guide.md#76-betroffenenrechte-art-1520-dsgvo)).

**Pseudonyme und Titel:** Pseudonyme von Personen sowie Titel von Fällen, Episoden und Aufgaben kurz halten. Keine Klarnamen und keine Angaben nach Art. 9 DSGVO eintragen: Diese Navigationsfelder werden unverschlüsselt gespeichert; eine technische Erkennung aller solchen Inhalte gibt es nicht. Details gehören ins passende Zusatzfeld. Die mitgelieferten Standardfelder `client-notes` und `standard-description` sind verschlüsselt und erhöht, `workitem-details` ist verschlüsselt und normal. Das gilt nur, solange die jeweilige Feldverschlüsselung aktiviert bleibt. Assistenz kann Aufgabendetails lesen, nicht die erhöhten Standardfelder von Person, Fall oder Episode.

### Kontaktstufen

Jede Person hat eine **Kontaktstufe**:

| Stufe | Beschreibung |
|---|---|
| **Nur Pseudonym** | Es ist nur das Pseudonym hinterlegt, dazu die Altersgruppe |
| **Mit Zusatzangaben** | Zusätzliche persönliche Angaben sind hinterlegt (eingeschränkter Zugriff, das Öffnen der Personen-Detailseite (einmal je Seitenaufruf) wird protokolliert) |

> **Hinweis:** Protokolliert (`VIEW_QUALIFIED`) wird das Öffnen der **Detailseite** (`/clients/<id>/`) einer Person der Kontaktstufe „Mit Zusatzangaben" (einmal je Seitenaufruf), ebenso das Öffnen ihrer Personenseite unter **Datenschutz → Betroffenenrechte** (`/privacy/data-subject-rights/<id>/`). Die Freitext-Prüfliste, das Bearbeiten-Formular derselben Person, ein Ereignis, ein Fall und ein Suchtreffer erzeugen keinen solchen `VIEW_QUALIFIED`-Eintrag. Für Personen-/Fall-Feldfilter und ausgegebene dynamische Personen-/Fallspalten bestehen die gesonderten Listen-Audits unten.

### Person anlegen

1. Navigieren Sie zu **Personen** (`/clients/`) und klicken Sie auf **Person anlegen** (oder direkt zu `/clients/new/`).
2. Füllen Sie das Formular aus:
   - **Pseudonym:** Einzigartiger Name innerhalb Ihrer Einrichtung (z. B. ein selbstgewählter Spitzname). Das Pseudonym darf innerhalb einer Einrichtung nur einmal vorkommen.
   - **Kontaktstufe:** Wählen Sie „Nur Pseudonym" oder „Mit Zusatzangaben".
   - **Altersgruppe:** „Unter 18", „18–26", „27+" oder „Unbekannt".
   - **Dokumentationstyp und Zusatzfelder:** Im mitgelieferten Personentyp stehen Notizen im Standardfeld `client-notes` (optional, sichtbar nach Rolle und Sensibilität).
3. Klicken Sie auf **Speichern**.

### Personen suchen

Nutzen Sie die Suche in der Kopfzeile, um Personen nach Pseudonym oder freigegebenen, unverschlüsselten Angaben mit Sensibilität Normal zu finden. Auf der **Personenliste** (`/clients/`) filtert sie die Liste direkt während der Eingabe. Die Treffer stehen in derselben alphabetischen Reihenfolge nach deutschen Regeln wie die Personenliste. Die Leiste über der Liste bietet zusätzlich **Kontaktstufe**, **Altersgruppe** und das **Filter-Panel**: Wählen Sie den Personentyp und seine zulässigen Feldbedingungen. Bei nur einem angebotenen Personentyp entfällt die Typauswahl. Es gelten die Regeln der [Ereignisliste](#ereignisliste); Personen ohne passenden Typ erfüllen auch **Nein** und **Nicht ausgefüllt** nicht. Die Erklärung der Kontaktstufen steht als Zeile unter der Tabelle.

Im Block **Kontakt-Eintrag** können Sie einen Typ, Feldbedingungen und einen Zeitraum kombinieren. Der Zeitraum funktioniert auch ohne Typ. Liegt das Bis-Datum vor dem Von-Datum, bleibt die Liste leer und nennt diesen Grund. **Ohne sichtbaren passenden Kontakt** zeigt Personen, bei denen kein direkt zugeordneter, für Ihre Rolle sichtbarer Kontakt alle Bedingungen erfüllt. Personen ohne einen sichtbaren Kontakt erscheinen ebenfalls.

**Nur mit gültigem Hausverbot** wird angeboten, wenn ein aktiver Hausverbots-Typ besteht, und verwendet die Bannerregel. Personenfilter und Zeilenmarker zeigen den Sicherheitsstatus auch ohne Leserecht für den Hausverbots-Typ; Inhalt und Grund bleiben geschützt. Die Leserechte für Kontaktbedingungen und fachliche Angaben bleiben unverändert.

Gültige eigene Feldbedingungen oder ein verwendeter Kontaktblock erzeugen `LIST_FIELD_FILTER` einmal je normalisiertem Filterzustand in der Sitzung, ohne Werte oder Personenkennungen. Typwahl allein, Stufe, Alter, Hausverbotsfilter allein und verworfene Bedingungen erzeugen diesen Eintrag nicht. Der Suchbegriff gehört nicht zu diesem Filterzustand: Tippen im Suchfeld erzeugt keinen Eintrag je Tastendruck. Der Suchbegriff wird nicht automatisch gespeichert; sein Chip entfernt ihn. [Gespeicherte Filter und Spalten](#2b-persönliche-listenansichten) stehen auch hier zur Verfügung.

> **Hinweis:** Personen mit aktivem Hausverbot tragen in der Liste das rote Badge **Hausverbot** (siehe [Hausverbot-Banner](#hausverbot-banner)).

### Detailseite der Person und Chronik

Die Detailseite einer Person (`/clients/<id>/`) zeigt:

- **Stammdaten:** Pseudonym, Kontaktstufe, Altersgruppe, Notizen
- **Chronik:** Alle bisherigen dokumentierten Kontakte dieser Person, neueste zuerst
- **Offene WorkItems:** Aufgaben und Hinweise, die dieser Person zugeordnet sind

Von der Detailseite aus können Sie über **Kontakt dokumentieren** direkt einen Kontakt für diese Person erfassen oder über **Aufgabe erstellen** eine Aufgabe anlegen.

### Person bearbeiten

1. Öffnen Sie die Detailseite der Person.
2. Klicken Sie auf **Bearbeiten**.
3. Ändern Sie die gewünschten Felder (z. B. Kontaktstufe hochsetzen).
4. Klicken Sie auf **Speichern**.

> **Hinweis:** Pseudonyme ändern und die Kontaktstufe hochsetzen dürfen Sie ab Fachkraft. Eine Person der Stufe „Mit Zusatzangaben“ herabsetzen dürfen nur Leitung oder Anwendungsbetreuung. Eine Änderung der Kontaktstufe wird automatisch im Audit-Log protokolliert.

> **Gleichzeitige Bearbeitung:** Bei einem Versionskonflikt wird nichts gespeichert. Solange Sie den Datensatz und die Felder weiterhin bearbeiten dürfen, stehen Ihre eigenen Eingaben im Formular; der Abschnitt „Aktueller Stand“ zeigt die zulässigen Serverwerte und markiert Abweichungen. Prüfen oder kopieren Sie die Eingaben und speichern Sie erst dann bewusst erneut: Ihre Formularwerte ersetzen dabei die entsprechenden Serverwerte. Auch nach Speicher- oder Uploadfehlern bleiben weiterhin zulässige Texte im Formular. Dateien müssen Sie erneut auswählen (#2539).

### Personen zusammenführen (Duplikate)

Wurde dieselbe Person versehentlich zweimal angelegt — etwa unter zwei Schreibweisen des Pseudonyms —, lassen sich die beiden Akten nachträglich zusammenführen. Schon beim **Anlegen** hilft ein Hinweis, das zu vermeiden: Sobald Sie ein Pseudonym eintippen, das einer bestehenden Person ähnelt, erscheint unter dem Feld „Ähnliche Person existiert bereits" mit einem Link auf die Akte. Der Hinweis blockiert nichts — Sie können trotzdem speichern.

Ist das Duplikat bereits entstanden:

1. Öffnen Sie die Akte der Person, die **aufgelöst** werden soll, und wählen Sie im Menü **Weitere Aktionen** (⋮) den Eintrag **Mit Duplikat zusammenführen**.
2. Suchen Sie die Ziel-Person — die Akte, die bestehen bleibt. Die Suche findet auch ähnliche Schreibweisen.
3. Die Bestätigungsseite zeigt **beide Akten im Vergleich** (Kontaktstufe, Altersgruppe, Anlagedatum, letzter Kontakt, Zahl der Ereignisse/Fälle/Anhänge) sowie eine Statistik-Warnung und den Frist-Hinweis. Welcher der beiden Wege gilt, sagt die Seite selbst:
   - **Direkt zusammenführen** — wenn beide Personen auf „Nur Pseudonym" stehen; das darf nur die **Leitung**.
   - **Antrag mit Bestätigung** — sobald eine der beiden Personen „Mit Zusatzangaben" trägt (oder eine Fachkraft den Weg geht). Geben Sie eine Begründung ein; bestätigt wird über **Datenschutz → Löschanträge**, wo der Antrag als eigene Art **Zusammenführung** mit Ziel erscheint. Bis dahin ist die Akte als „Zusammenführung beantragt" gekennzeichnet und bleibt nutzbar.

Was dabei passiert:

- **Ereignisse, Fälle, Aufgaben und die Merkliste wandern vollständig** zur Ziel-Akte. Bei den Zusatzangaben behält das Ziel seine Werte; Angaben der Quelle füllen nur leere Felder. Die Kontaktstufe steigt auf die höhere der beiden — nie umgekehrt.
- Die aufgelöste Akte verschwindet aus Liste, Suche und Auswahlfeldern und liegt mit dem Vermerk „zusammengeführt in …" im **Papierkorb**. Bis zum Ablauf der Papierkorb-Frist kann die Anwendungsbetreuung dort **Zusammenführung aufheben** — die gewanderten Einträge kehren zurück; seit der Zusammenführung neu erfasste bleiben beim Ziel. Danach wird die leere Hülle wie jede gelöschte Person endgültig anonymisiert; der Verweis auf das Ziel bleibt. Liegt auf einer der beiden Akten eine **Aufbewahrungssperre** (Legal Hold), ist das Aufheben so lange nicht möglich — die Anwendungsbetreuung erhält dann eine entsprechende Meldung. Ebenfalls abgewiesen wird das Aufheben, wenn die behaltene Person vor der Zusammenführung keinen Dokumentationstyp hatte und Werte in Zusatzfeldern trägt, die die Zusammenführung nicht befüllt hat (auch seither erstmals befüllte): Diese Felder zuerst leeren, dann erneut aufheben — die Meldung sagt das. Ein geschlossener Fall ist schreibgeschützt: Würde er beim Zusammenführen, beim Bestätigen des Antrags oder beim Aufheben die Person wechseln, wird der Vorgang mit dem Hinweis „Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich.“ abgewiesen; Leitung oder Anwendungsbetreuung öffnen den Fall dafür zuerst wieder.
- In einer **Datenauskunft nach Art. 15 DSGVO** weist die Ziel-Akte im Abschnitt „Zusammenführungen" aus, welche Akte wann in sie überführt wurde; die Auskunft über die aufgelöste Akte nennt umgekehrt „Zusammengeführt in". Das Zugriffsprotokoll der aufgelösten Akte bleibt an deren Datensatz — eine Auskunft über die volle Historie beider Vorgänger beantworten Sie mit **beiden** Auskünften.

> **Offline:** Auf Geräten zwischengespeicherte Daten der aufgelösten Akte werden beim nächsten Abgleich verworfen. Wurde zu ihr **offline bereits ein Ereignis erfasst**, aber noch nicht übertragen, wird es nicht automatisch auf die Ziel-Akte umgebucht — es landet wie bei einer Löschung in der **Konfliktliste** (Dead-Letter) zur Nachbearbeitung, damit nichts still im Namen der erfassenden Person umgeschrieben wird.

---

## 5. Hinweise und Aufgaben (WorkItems)

Aufgaben und Wiedervorlagen erscheinen, wenn Ihre Einrichtung das Modul **Aufgaben** aktiviert hat. Bei ausgeschaltetem Modul entfallen die Aufgabenansichten auch im zuletzt synchronisierten Offline-Modus. Nach dem Wiedereinschalten sind gespeicherte Aufgaben wieder erreichbar.

Aufgaben ohne Person bleiben sichtbar. Aufgaben zu Personen im Papierkorb oder zu inaktiven Personen fehlen in Posteingang, Zeitstrom, Fokus, Profil, Navigationszählern und Übergabe; ihre Detaillinks und für Bearbeitungsberechtigte auch ihre Bearbeitungslinks liefern 404. Auch Kontakte, Hausverbote und Aktivitäten mit Personen-, Ereignis-, Aufgaben- oder Fallziel im Zeitstrom schließen diese Personen aus; Einträge ohne Personenbezug bleiben sichtbar. Nach Wiederherstellung der weiterhin aktiven Person ist der zulässige Aufgabenbestand wieder sichtbar. Auch Favoriten und zuletzt besuchte Personen im Profil schließen gelöschte oder inaktive Personen aus. Ereignislisten und Kontaktzähler im Profil, der Kontaktzähler in der Kennzahlenzeile des Zeitstroms sowie Ereignisse in der Übergabe berücksichtigen nur für die Rolle sichtbare, nicht gelöschte Dokumentation aktiver Personen außerhalb des Papierkorbs oder ohne Personenbezug.

Die gewöhnliche Personenakte und ihre Lösch-, Zusammenführungs-, Herabstufungs- und Aufbewahrungssperrformulare liefern für gelöschte oder inaktive Personen 404. Auch die Ereignisliste, Ereignis-Detail- und Anhanglinks, die Ereignissuche und der gewöhnliche Ereignis-CSV-Export schließen Ereignisse zu gelöschten oder inaktiven Personen aus; zulässige Ereignisse ohne Person bleiben sichtbar. Statusantworten und deren Wiederholungen liefern für solche Personenaufgaben 404 vor der Ausgabe von Aufgabeninhalten. Der beim Nachladen angezeigte Erledigt-Zähler zählt nur lesbare Aufgaben. Ein offener Löschantrag allein sperrt diese Leser nicht; Wiederherstellung einer weiterhin aktiven Person macht den zulässigen Bestand wieder sichtbar. Die personenbezogene Statistikrangliste zeigt nur aktive Personen außerhalb des Papierkorbs; die nächste sichtbare Person rückt nach. Aggregierte Statistikzahlen bleiben davon unberührt.

**WorkItems** dienen der teaminternen Kommunikation. Es gibt zwei Typen:

| Typ | Beschreibung |
|---|---|
| **Hinweis** | Information für das Team, die keine direkte Handlung erfordert |
| **Aufgabe** | Konkreter Arbeitsauftrag, der erledigt werden muss |

### Status-Lebenszyklus

```
Offen → In Bearbeitung → Erledigt
              ↓
          Verworfen
```

WorkItems können drei Prioritätsstufen haben: **Normal**, **Wichtig** oder **Dringend**. Dringende Aufgaben erscheinen oben in der Liste.

### Posteingang öffnen

Navigieren Sie zu **Aufgaben** (`/workitems/`). Die Inbox zeigt:

- **Offen:** Neue Aufgaben und Hinweise, die Ihnen zugewiesen sind oder noch keiner Person zugewiesen wurden
- **In Bearbeitung:** Aufgaben, die Sie (oder Kolleg:innen) übernommen haben
- **Erledigt in den letzten 7 Tagen:** Erledigte oder verworfene Einträge

### Zähler in der Navigation

Am Navigationspunkt **Aufgaben** zeigt ein Zähler die offenen Aufgaben, die Ihnen zugewiesen oder noch niemandem zugewiesen sind; ein roter Zähler daneben nennt die überfälligen. Am Bereich **Datenschutz** und an dessen Reitern **Löschanträge** und **Berichtigungen** stehen die offenen Anträge, die Sie dort prüfen dürfen. Die Zähler nennen nur Anzahlen, keine Inhalte; bei null erscheint kein Zähler.

Die Zähler aktualisieren sich selbst, ohne dass Sie die Seite neu laden: in einem sichtbaren Tab alle 30 Sekunden und sofort, wenn Sie in den Tab zurückkehren oder die Verbindung zurückkommt. Diese Aktualisierung zählt nicht als Aktivität; ein offener Tab hält Ihre Sitzung also nicht offen, und nach der automatischen Abmeldung folgt der nächste Klick wie gewohnt zur Anmeldung. Nach der Abmeldung oder wenn Ihnen die Berechtigung fehlt, endet die Aktualisierung. Bei einer Störung bleiben die zuletzt angezeigten Zahlen stehen.

### Status ändern

Direkt in der Inbox-Karte eines WorkItems können Sie den Status per Klick ändern:

Bei einer **offenen** Aufgabe:

- **„Übernehmen"** – übernimmt die Aufgabe automatisch auf Ihren Namen
- **„Als erledigt markieren"** – schließt die Aufgabe ab
- **„Als nicht relevant schließen"** – verwirft die Aufgabe, ohne sie zu löschen

Bei einer Aufgabe **in Bearbeitung**: **„Erledigt"** schließt sie ab; **„Zurücksetzen"** setzt sie wieder auf offen.

Die Liste aktualisiert sich ohne Seitenneuladung.

### Aufgabe oder Hinweis erstellen

1. Klicken Sie in der Inbox auf **Aufgabe erstellen** (oder navigieren Sie zu `/workitems/new/`).
2. Füllen Sie das Formular aus:
   - **Typ:** „Aufgabe" oder „Hinweis"
   - **Titel:** Kurze, prägnante Beschreibung
   - **Dokumentationstyp und Standardfeld:** Details stehen im konfigurierten Zusatzfeld; der mitgelieferte Typ verschlüsselt dieses Feld.
   - **Priorität:** Normal, Wichtig oder Dringend
   - **Zu erledigen bis** und **Uhrzeit:** Frist der Aufgabe (optional). Die Uhrzeit, etwa „15:14“, ist nur zusammen mit einem Datum möglich; ohne Uhrzeit gilt die Aufgabe für den ganzen Tag.
   - **Zugewiesen an:** Eine bestimmte Person aus Ihrer Einrichtung (optional – leer lassen, wenn die Aufgabe für alle gilt)
   - **Person:** Falls die Aufgabe eine bestimmte Person betrifft (optional)
3. Klicken Sie auf **Speichern**.

> **Tipp:** Wenn Sie von der Detailseite der Person aus eine neue Aufgabe erstellen, ist die Person bereits vorausgefüllt.

### Aufgabe bearbeiten

1. Öffnen Sie die Aufgabe per Klick auf den Titel.
2. Auf der Detailseite klicken Sie auf **Bearbeiten**.
3. Ändern Sie die gewünschten Felder und speichern Sie.

> **Gleichzeitige Bearbeitung:** Bei einem Versionskonflikt wird nichts gespeichert. Die Bearbeitungsseite wird erneut geöffnet und zeigt den gespeicherten Stand. Prüfen Sie diesen Stand und geben Sie Ihre eigenen, noch nicht gespeicherten Änderungen erneut ein.

### Filter: Mir zugewiesen

In der Inbox-Ansicht können Sie den Filter **„Mir zugewiesen"** aktivieren. Dann sehen Sie ausschließlich Aufgaben und Hinweise, die Ihnen persönlich zugewiesen sind — allgemeine (nicht zugewiesene) Einträge und Einträge für andere Personen werden ausgeblendet.

Der Filter ist hilfreich, wenn Sie sich einen klaren Überblick über Ihre eigenen offenen Punkte verschaffen möchten, ohne von der gesamten Teamliste abgelenkt zu werden.

### Bulk-Edit

Wenn Sie mehrere Aufgaben gleichzeitig bearbeiten möchten, nutzen Sie den Bulk-Edit-Modus:

1. Wählen Sie in der Inbox die gewünschten Aufgaben über die **Checkbox** links neben jeder Karte aus.
2. Oben erscheint ein **Bulk-Dropdown** mit den verfügbaren Aktionen.
3. Ändern Sie zentral **Status**, **Priorität** oder **Zuweisung** für alle ausgewählten Einträge auf einmal. Bei der Zuweisung wählen Sie eine Fachkraft oder ausdrücklich **Zuweisung entfernen**; ohne Auswahl ändert sich nichts.
4. Bestätigen Sie die Änderung — alle markierten Einträge werden gemeinsam aktualisiert.

Die Auswahl umfasst nur sichtbare Aufgaben. Nach einem Filterwechsel oder dem Zuklappen erledigter Aufgaben werden verborgene Einträge aus der Auswahl entfernt. Für neue Zuweisungen bieten die Formulare nur aktive, für Aufgaben berechtigte Zugänge derselben Einrichtung an. Im Filter „Zugewiesen an“ bleiben deaktivierte Zugänge verfügbar, damit historische Aufgaben auffindbar bleiben.

### Erinnerung vs. Frist

Aufgaben kennen zwei unterschiedliche Zeit-Felder:

| Feld | Bedeutung |
|---|---|
| **Zu erledigen bis** | Fälligkeitstermin — wann die Aufgabe spätestens erledigt sein muss |
| **Uhrzeit** | Optionale Uhrzeit zur Frist, als Ortszeit der Einrichtung. Sie steht in Liste und Detailansicht neben der Frist, etwa „Heute · 15:14 Uhr“ |
| **Wiedervorlage am** | Datum, ab dessen Vortag die Aufgabe beim Öffnen der Inbox/Liste hervorgehoben wird — üblicherweise vor der Frist |

**Beispiel:** **Zu erledigen bis** ist der 15.04., **Wiedervorlage am** setzen Sie auf den 10.04. Am 09.04. erscheint das gelbe Badge „Morgen fällig“, ab 10.04. das orange Badge „Heute fällig“ bis zum Abschluss. Es gibt keine E-Mail, Push-Nachricht oder Hintergrundbenachrichtigung.

Beide Felder sind optional. Sie können eine Aufgabe auch nur mit Frist oder nur mit Erinnerung anlegen.

Die Uhrzeit ändert nur die Reihenfolge innerhalb eines Tages: Aufgaben ohne Uhrzeit stehen zuerst, danach die mit Uhrzeit aufsteigend, online wie offline. Überfällig wird eine Aufgabe weiterhin erst am Tag nach der Frist, auch wenn ihre Uhrzeit schon vorbei ist; Fälligkeitsfilter, Erinnerungen und Zähler rechnen ebenfalls tageweise. Wer das Datum einer Aufgabe mit Uhrzeit entfernen will, leert auch die Uhrzeit; sonst meldet das Formular einen Fehler am Feld „Uhrzeit“.

### Wiederkehrende Fristen

Für wiederkehrende Aufgaben (z. B. monatliche Beratungsgespräche, wöchentliche Check-ins) können Sie einen **Wiederholungs-Rhythmus** hinterlegen (z. B. wöchentlich, monatlich).

Sobald Sie eine solche Aufgabe auf Status **„Erledigt"** setzen, wird automatisch eine **Folge-Aufgabe** mit demselben Titel und neuem Termin nach dem gewählten Rhythmus erzeugt. So müssen Sie die Aufgabe nicht manuell jedes Mal neu anlegen.

---

## 6. Suche

Die **Suche** findet Personen nach Pseudonym oder Angaben und Ereignisse nach Personen-Pseudonym oder Inhaltsfeldern. Durchsucht werden freigegebene, unverschlüsselte Angaben mit Sensibilität Normal. Reine Feldtreffer bei Personen zeigt die Suche mit „Treffer in den Angaben“. In der Fallliste gilt dieselbe Regel für Titel und Fallangaben. Personentreffer stehen in Schnellsuche, Suchseite und Zusammenführen-Suche alphabetisch nach deutschen Regeln wie in der Personenliste. Die Suche ist auf zwei Wegen erreichbar:

### Globale Suche (Schnellsuche)

Das gemeinsame Suchfeld ist auf angemeldeten Online-Seiten **dauerhaft in der Kopfzeile** sichtbar, auf Desktop und Smartphone. Es wird für Rollen mit fachlichem Suchzugriff angezeigt. Ist **Schnell verlassen** ausgeblendet, nutzt die Suche die gesamte Zeile.

1. Beginnen Sie mit der Eingabe im Suchfeld. Nach einer kurzen Verzögerung erscheinen Ergebnisse als Dropdown.
2. Es werden maximal **5 Personen** und **5 Ereignisse** angezeigt.
3. Klicken Sie auf einen Treffer, um direkt zur Detailseite zu springen. Mit den Pfeiltasten wählen Sie einen Vorschlag, die Eingabetaste öffnet ihn.
4. Über **„Alle Ergebnisse anzeigen"** gelangen Sie zur vollständigen Suchseite.

> **Tipp:** Mit der Escape-Taste schließen Sie das Such-Dropdown.

**Auf Listenseiten:** Bei Personen, Kontakten, Fällen und Feldvorlagen filtert das Suchfeld die Liste direkt während der Eingabe. Der Begriff steht bei Personen, Kontakten und Fällen als Chip **Suche: …** bei den aktiven Filtern; die Adresse wird dabei ersetzt, sodass der Browser-Verlauf nicht mit jedem Zwischenstand wächst. Das Dropdown öffnet sich hier nicht von selbst: Ab zwei Zeichen öffnen Sie es mit dem Knopf **Überall suchen ↓** im Feld oder mit der Pfeil-nach-unten-Taste. Die Eingabetaste führt weiterhin zur vollständigen Suchseite. Fälle und Feldvorlagen haben kein eigenes Suchfeld mehr. Ohne JavaScript steht im Filter-Panel das Feld **Suchbegriff** mit **Filtern**; bei den Feldvorlagen steht ein Suchfeld mit **Filtern** in der Leiste.

**In der Verwaltungsübersicht:** Auf der Seite **Verwaltung** schlägt das Suchfeld der Anwendungsbetreuung statt Personen und Kontakten bis zu fünf Feldvorlagen vor, deren Name oder Slug den Begriff enthält; inaktive Vorlagen tragen den Vermerk „Inaktiv“. Ein Treffer öffnet die Vorlage zum Bearbeiten. Darunter führen **Alle Feldvorlagen-Treffer** in die gefilterte Feldvorlagenliste und **Überall suchen** zur globalen Suche. Die Eingabetaste öffnet die gefilterte Feldvorlagenliste. Die Suche der Feldvorlagenliste findet Vorlagen ebenfalls über den Slug.

Die Suche ist auf 30 Anfragen pro Minute begrenzt. Ist die Grenze erreicht, steht im Dropdown und auf der Suchseite: „Zu viele Anfragen in kurzer Zeit. Bitte kurz warten und es erneut versuchen.“

### Vollständige Suchseite

Für umfangreichere Recherchen steht die Suchseite unter `/search/` zur Verfügung. Sie ist über den Link „Alle Ergebnisse anzeigen" in der Schnellsuche erreichbar; ebenso führt die Eingabetaste im Suchfeld der Kopfzeile direkt dorthin. Auf der Suchseite aktualisiert dasselbe Feld die vollständigen Ergebnisse. Die Suche in der Übersicht der Dokumentationstypen bleibt getrennt davon.

- Die **Gruppenübersicht** zeigt je Gruppe bis zu **10 Treffer**, nennt in der Gruppenüberschrift aber immer die **Gesamtzahl**.
- Über die Filter-Chips **„Alle Typen · Nur Personen (N) · Nur Ereignisse (N)"** schränken Sie auf einen Typ ein (`?type=person` bzw. `?type=event`); in der gefilterten Liste blättern Sie seitenweise durch alle Treffer.
- Am Seitenende erklärt der Block **„Was die Suche nicht findet"**, welche Daten bewusst nicht durchsucht werden.

> **Hinweis:** Felder, die als verschlüsselt konfiguriert sind, werden in der Suche nicht durchsucht.

### Tippfehler-tolerante Suche (Fuzzy)

Die Suche findet auch Treffer, wenn Sie sich vertippen oder ein Name in einer ähnlichen Schreibweise hinterlegt ist. Beispiele:

- Die Eingabe **„Muller"** findet auch **„Müller"**.
- Die Eingabe **„Tomas"** findet auch **„Thomas"**.

Technisch basiert das auf einer Trigramm-Ähnlichkeit der PostgreSQL-Datenbank (pg_trgm) — Sie müssen sich darum nicht kümmern.

**Ähnlichkeits-Schwelle:** Pro Einrichtung kann Ihre Administration einstellen, wie „streng" die Fuzzy-Suche arbeitet (Wertebereich 0.0–1.0, Standard ca. 0.3). Ein **niedrigerer Wert** liefert mehr Treffer, aber auch mehr falsche Vorschläge; ein **höherer Wert** ist strenger und zeigt nur sehr ähnliche Begriffe.

---

## 7. Statistik und Export

> **Zugriff:** Statistik und Exporte sind nur für **Leitungen** und **Administratoren** verfügbar.

### Die drei Reiter im Überblick

Der Bereich **Statistik** hat drei Reiter. Sie unterscheiden sich nach Aufgabe, Schutz der Zahlen und Datenquelle. Alle beziehen sich auf die eigene Einrichtung; Zugriff haben Leitung und Anwendungsbetreuung.

| Reiter | Wofür / für wen | Kleinstfallzahlen und Pseudonyme | Datenquelle |
|---|---|---|---|
| **Übersicht** | Interner Blick auf Kennzahlen, Diagramme und Tabellen | am Bildschirm keine Kleinstfall-Unterdrückung; Top-Personen mit Pseudonym | Monats-Aggregate mit Live-Fallback; Personenkennzahlen live über den Gesamtzeitraum; mit Dokumentationstyp-Filter vollständig live |
| **Datensatz-Berichte** | Vorschau und Dateien für eine bestimmte Frage, etwa **Allgemeine Kennzahlen**, Beispiel-Sachbericht, Beratungsstunden, Spritzentausch oder **Summe von Zahlenfeldern** | Kleinstfallzahlen unterdrückt, keine Personen-Pseudonyme | live; Ausnahme: PDF des Beispiel-Sachberichts hybrid aus Monats-Aggregaten mit Live-Fallback und live gezählten unterschiedlichen Personen |
| **Freigaben** | Interne Kontrolle herausgegebener Berichtszeiträume | keine Statistik | markierte Herausgaben im Audit-Log |

**Gemeinsamer Zeitraum:** Übersicht und Datensatz-Berichte nutzen dieselbe Zeitraum-Leiste; ein Reiterwechsel behält den Zeitraum. Freigaben zeigt die Herausgaben unabhängig davon und reicht den Zeitraum an die anderen Reiter weiter. Der Dokumentationstyp-Filter gilt nur für die Übersicht und deren Ereignisliste, nicht für die Datensatz-Berichte.

**Warum Zahlen abweichen können:**

1. **Unterdrückung:** Datensatz-Berichte unterdrücken kleine Werte nach der K-Anonymitäts-Schwelle der Einrichtung (Standard 5); zusätzliche Werte können zum Schutz vor Rückrechnung entfallen. Die Übersicht zeigt intern die ununterdrückten Zahlen. Unterdrückung allein ist keine Zusicherung, dass eine Herausgabe anonym ist.
2. **Grundgesamtheit:** Die Übersicht zählt Ereignisse unabhängig von ihrer Berichtszuordnung. Berichte zählen je nach Definition beispielsweise zugeordnete Ereignisse, Ereignisse mit Personenbezug, Personen oder Beiträge zu einer Zahlenfeld-Summe. Berichtskarten und Tabellen benennen die jeweilige Menge; ausdrücklich ausgeschlossene Typen können deshalb in der Übersicht, aber nicht in einer Berichtsauswertung enthalten sein.
3. **Datenquelle:** Live-Abfragen sehen den aktuellen Bestand und verlieren gelöschte Ereignisse. Gespeicherte Monats-Aggregate können vergangene Ereigniszahlen erhalten; fehlende Snapshots und Teilmonate werden live abgefragt. Unterschiedliche Personen werden live über den gesamten Zeitraum gezählt, **nicht** als Summe monatlicher Personenzahlen. Beachten Sie den Quellenausweis je Format.

| Sie möchten … | Ort |
|---|---|
| intern den Verlauf der Arbeit ansehen | **Übersicht** |
| Einzelereignisse mit Pseudonymen intern weiterverarbeiten | **Übersicht → Ereignisliste** |
| Eckzahlen oder eine fachliche Auswertung als Datei herausgeben | **Datensatz-Berichte**, etwa **Allgemeine Kennzahlen** |
| frühere Herausgaben und überschneidende Zeiträume prüfen | **Freigaben** |

> **Tipp:** Nutzen Sie für Zahlen nach außen die Datensatz-Berichte. Geben Sie in der Exportleiste Empfänger und Zweck an und prüfen Sie [Freigaben](#freigaben-leitung--admin). Die Vorschau ist keine Herausgabe; der Datei-Download wird protokolliert. Eine Weitergabe braucht auch mit Unterdrückung eine fachliche und datenschutzrechtliche Prüfung.

### CSV-Daten importieren

Der Import-Assistent für Personen und Ereignisse ist nur für die **Anwendungsbetreuung** verfügbar und bei ausgeschaltetem Modul **Personen** gesperrt. Sie finden die vollständige Schritt-für-Schritt-Anleitung mit Dateigrenzen, Zuordnung, Probelauf, Übernahme und Abbruch im [Admin-Handbuch § 2.12 „Import-Assistent"](admin-guide.md#212-import-assistent). Anders als Dateianhänge wird die Importdatei nicht auf Viren gescannt.

### Statistik-Dashboard

1. Navigieren Sie zu **Statistik** (`/statistics/`).
2. Wählen Sie einen Zeitraum:
   - **Letzte 30 Tage** (Standard)
   - **Letzte 90 Tage**
   - **Letzte 180 Tage**
   - **Kalenderjahr** (mit Jahres-Navigation, siehe unten)
   - **Eigener Zeitraum:** Geben Sie Start- und Enddatum manuell ein.

   > Die drei „Letzte N Tage"-Fenster sind **rollierend** und enden heute; beide Enden zählen mit, „Letzte 30 Tage" umfasst also genau 30 Tage. Kalenderwörter stehen ausschließlich für Kalendereinheiten — deshalb heißt der kalendarische Zeitraum „Kalenderjahr" und die rollierenden Fenster nach ihrer Länge.
3. Das Dashboard aktualisiert sich automatisch und zeigt aggregierte Kennzahlen zu Kontaktzahlen, Dokumentationstypen und Personengruppen.

> **Hinweis:** Der Reiter „Übersicht" — dieses Dashboard — zählt die Ereignisse des Zeitraums **unabhängig von ihrer Berichtszuordnung**: auch solche, deren Dokumentationstyp keinem Bericht zugeordnet oder ausdrücklich von den Berichten ausgenommen ist. Die Berichtszuordnung (in der Konfiguration „Berichtsschlüssel") wirkt sich erst im Reiter „Datensatz-Berichte" auf die Zahlen aus — die beiden Reiter können im selben Zeitraum deshalb unterschiedliche Zahlen zeigen; weitere Gründe dafür nennt der Abschnitt „Datensatz-Berichte". Welche Grundgesamtheit eine einzelne Tabelle auswertet, steht jeweils unter ihrer Überschrift: „Kontakte nach Altersgruppe" zählt zum Beispiel nur Ereignisse mit Personenbezug.

### Jahresnavigation

Um die Daten eines bestimmten Jahres zu sehen:

1. Klicken Sie auf **Kalenderjahr**.
2. Mit den Pfeil-Buttons links und rechts neben der Jahreszahl navigieren Sie zum vorherigen oder nächsten Jahr.
3. Beim aktuellen Jahr wird der Zeitraum vom 01.01. bis heute angezeigt, bei vergangenen Jahren das vollständige Jahr (01.01. – 31.12.).

### Trend-Charts

Unterhalb der Kennzahlen zeigt das Dashboard drei interaktive Diagramme:

| Diagramm | Beschreibung |
|----------|-------------|
| **Kontakte im Zeitverlauf** | Liniendiagramm mit monatlicher Aufschlüsselung der Kontakte (Gesamt, Anonym, Nur Pseudonym, Mit Zusatzangaben) |
| **Dokumentationstypen** | Balkendiagramm mit der Verteilung nach Dokumentationstyp (z. B. Kontakt, Beratungsgespräch, Spritzentausch) |
| **Altersgruppen** | Ringdiagramm mit der demografischen Verteilung nach Altersgruppe |

Die Charts aktualisieren sich automatisch beim Wechsel des Zeitraums.

**Datenquellen-Anzeige:** Ohne Dokumentationstyp-Filter zeigt die Legende im Liniendiagramm, ob ein Datenpunkt aus einem **Snapshot** (vorberechnete Monatsdaten) oder aus **Live-Daten** (aktuelle Datenbankabfrage) stammt. Snapshots stellen sicher, dass historische Trends auch nach Ablauf von Löschfristen erhalten bleiben; mit Dokumentationstyp-Filter rechnet das Diagramm vollständig live.

**Dokumentationstyp-Filter:** Über das Dropdown „Alle Dokumentationstypen" oberhalb der Charts können Sie die Ansicht auf einen bestimmten Dokumentationstyp einschränken.

> **Hinweis:** Die Charts werden beim Drucken nicht angezeigt. Nutzen Sie für Berichtsdateien den Reiter „Datensatz-Berichte“.

### Ereignisliste (CSV, intern)

Die Übersicht bietet **„Ereignisliste (CSV, intern, mit Pseudonymen)“**. Die Datei enthält Einzelereignisse des gewählten Zeitraums, bei gewähltem Dokumentationstyp nur diesen Typ. Statische Spalten sind Datum, Uhrzeit, Dokumentationstyp, Person, Kontaktstufe und Altersgruppe; hinzu kommen die für Ihre Rolle sichtbaren dynamischen Felder, ausgenommen Dateifelder (Anhänge bleiben im geschützten Dateidownload). Die Spalte **„Person“** kann ein Pseudonym enthalten. Pseudonyme bleiben personenbezogen: Dies ist **keine anonymisierte Statistik**. Eine Weitergabe setzt eine passende Rechtsgrundlage voraus; für Zahlen nach außen nutzen Sie die Datensatz-Berichte. Ist das Modul **Personen** ausgeschaltet, enthält die Datei weiterhin alle Kontakte des Zeitraums, die Spalten Person, Kontaktstufe und Altersgruppe bleiben dann leer.

In der Nacht zur Winterzeit gibt es die Uhrzeiten von 02:00 bis 02:59 Uhr zweimal. Nur dort steht in der Spalte **„Uhrzeit“** zusätzlich, welche Stunde gemeint ist: `02:30 Sommerzeit` für die erste, `02:30 Winterzeit` für die zweite. Bei englischer Oberfläche lauten die Kennzeichen `daylight-saving time` und `standard time`. Tabellenkalkulationen lesen diese Zellen als Text.

Heißt ein Zusatzfeld wie eine der festen Spalten, bekommt seine Überschrift eine Nummer, zum Beispiel **„Datum (2)“**. Die feste Spalte behält ihren Namen.

1. Wählen Sie im Statistik-Dashboard Zeitraum und gegebenenfalls Dokumentationstyp.
2. Tragen Sie optional **Empfänger** und **Zweck** in der Exportleiste ein.
3. Klicken Sie auf **Ereignisliste (CSV, intern, mit Pseudonymen)**. Die Datei heißt `export_YYYY-MM-DD_YYYY-MM-DD.csv`.

Der erfolgreiche Download wird im Audit-Log als Herausgabe geführt und erscheint unter **Freigaben**.

### PDF-Export

PDF-Dateien erhalten Sie im Reiter **Datensatz-Berichte**: Jede Berichtskarte bietet CSV, JSON, XML und PDF in der gemeinsamen Exportleiste. Wählen Sie den Bericht und prüfen Sie Vorschau, Grundgesamtheit, Unterdrückung und Datenquelle; geben Sie optional Empfänger und Zweck an und klicken Sie auf **PDF-Export**. Der Download enthält die für dieses Format vorbereiteten, unterdrückten Berichtsdaten ohne Personen-Pseudonyme. Der Beispiel-Sachbericht hat dabei eine andere Datenquelle als seine Live-Vorschau (siehe unten). Die Übersicht selbst bietet keinen PDF-Export; auch `internal=1` ist kein interner PDF-Modus.

### Beispiel-Sachbericht

Der Beispiel-Sachbericht erstellt einen strukturierten Sachbericht nach einem festen Beispiel-Layout. Er ist ein anpassbares Beispiel bzw. eine Vorlage — kein verbindlicher oder aktueller Behördennachweis und keine Garantie für landesspezifische Anforderungen.

1. Wählen Sie den Zeitraum. Er gilt für den gesamten Statistik-Bereich und bleibt beim Wechsel zwischen den Reitern erhalten.
2. Öffnen Sie den Reiter **Datensatz-Berichte** und wählen Sie die Karte **Beispiel-Sachbericht**.
3. Klicken Sie unter der Vorschau auf **PDF-Export**. Die Datei wird heruntergeladen (Dateiname: `sample-report-1_YYYY-MM-DD_YYYY-MM-DD.pdf`).

> **Tipp:** Für Halbjahresberichte wählen Sie „Eigener Zeitraum" und setzen Start- und Enddatum auf den 01.01. bzw. 30.06. (oder 01.07. – 31.12.). „Letzte 180 Tage" ist ein rollierendes Fenster und trifft nie exakt ein Kalenderhalbjahr.

**Datenquelle des Beispiel-Sachbericht-PDFs: Monats-Aggregate mit Live-Fallback.** Vollständige vergangene Monate werden aus vorhandenen Monats-Auswertungen gelesen; fehlende Snapshots und Teilmonate werden live berechnet. So können gespeicherte Ereigniszahlen nach Ablauf der Löschfristen erhalten bleiben. „Unterschiedliche Personen“ wird dagegen live über den Gesamtzeitraum gezählt, nicht monatlich addiert. Die Fußzeile nennt die Quelle und gegebenenfalls den Stand der verwendeten Monats-Aggregate. Vorschau und CSV/JSON/XML dieses Berichts rechnen live; sie können deshalb vom PDF desselben Zeitraums abweichen.

### Datensatz-Berichte (CSV / JSON / XML / PDF)

Bei aktivem Modul **Zeitbudget** zeigt **Zeitauswertung** Ereignisse und
dokumentierte Minuten je aktivem Kontakttyp mit Dauerfeld. Dazu kommen
die Anteile „Davon abrechenbar“ und „Davon mit Fallbezug“ sowie die
Gesamtsummen. Kontakte ohne verwertbare Dauer zählen zur Ereigniszahl.
Vorschau, CSV und PDF verwenden dieselbe Unterdrückung. Sind kleine
Gruppen über Differenzen ermittelbar, bleiben auch Teil- und Gesamtsummen
verborgen. Eine zweite Aufschlüsselung „Zeit nach Fallbezug“ zeigt
dieselben Kontakte ohne Fall, mit Fall ohne Wirkungsziel, an offenen und
an erreichten Wirkungszielen. Ein Ziel zählt als erreicht, wenn es
spätestens am letzten Tag des Zeitraums als erreicht markiert wurde.
Maßgeblich ist der aktuelle Stand: Wird die Markierung zurückgenommen,
zählt das Ziel in keinem Zeitraum mehr als erreicht; ein erneutes Markieren
setzt das heutige Datum.
Eine Zeile erscheint erst ab k verschiedenen Personen; Kontakte ohne
Person zählen dabei einzeln. Die Minuten dieser zweiten Aufschlüsselung
erscheinen nur, wenn die Kontakte mit Dauer jeder Zeile von mindestens k
Personen stammen.
Die Spalte „Aufschlüsselung“ trennt beide Tabellen in Vorschau, CSV und
PDF. Sie erscheint nur, solange die erste Tabelle ihre Gesamtzahl der
Ereignisse zeigt; sonst nennt ein Hinweis die Unterdrückung. Ihre Minuten
erscheinen nur vollständig und nur, solange auch die Gesamtsummen
sichtbar sind. Zeilen je Fall, Person oder Fachkraft gibt
es nicht.

Der Bericht **„Summe von Zahlenfeldern“** erscheint im Reiter **Datensatz-Berichte**, sobald mindestens ein aktiver, nicht ausgeschlossener Ereignis-Typ ein aktives Zahlenfeld zum Berichtsschlüssel `quantity_units` trägt. Typen ohne gebundenes Zahlenfeld oder mit Typ-Berichtsschlüssel `excluded` („Gehört ausdrücklich in keinen Bericht“) werden weder gezählt noch für diesen Bericht unter „Erscheint in“ genannt. Er zeigt je Typ Ereignisse, beitragende Ereignisse und die Stückzahl-Summe des gewählten Zeitraums. Vorschau und CSV/PDF geben dieselben unterdrückten Werte aus; wenn weniger als *k* Ereignisse zur Summe beitragen, bleibt die Summe verborgen.

Der Reiter **Datensatz-Berichte** listet alle Berichtsstandards, die für Ihre Einrichtung eingerichtet sind — der Beispiel-Sachbericht ebenso wie weitere, die Ihre Administration ergänzt hat.

1. Wählen Sie die **Karte** des gewünschten Berichts. Jede Karte nennt in einem Satz, was der Bericht zeigt, welche Grundgesamtheit er auswertet und ob er live rechnet oder aus Monats-Auswertungen liest.
2. Darunter erscheint eine **Vorschau** mit den Zahlen des gewählten Zeitraums. Die Adresse merkt sich die Auswahl (`?ansicht=datensaetze&bericht=…`), Lesezeichen und Zurück-Taste funktionieren.
3. Über die gemeinsame Exportleiste mit optionalem **Empfänger** und **Zweck** laden Sie **CSV**, **JSON**, **XML** oder **PDF** herunter. CSV eignet sich für Tabellenkalkulationen, JSON und XML für andere Systeme. Jede Datei wird neu erzeugt; beim Beispiel-Sachbericht liest nur das PDF hybrid aus Monats-Aggregaten, die anderen Formate live.

Ein Zeitraum-Klick verwirft die Berichtsauswahl nicht — Karte und Vorschau bleiben stehen, die Zahlen aktualisieren sich.

**Vollständigkeitshinweise:** Über der Vorschau steht, was der Bericht *nicht* zeigt — zum Beispiel Ereignisse, deren Dokumentationstyp keiner Berichtskategorie zugeordnet ist, oder Ereignisse ohne Personenbezug. Eine gelbe **Hinweis**-Markierung bedeutet: Es fehlen Daten, die Zahlen sind also zu niedrig. Eine graue **Info**-Markierung bedeutet: Die Daten sind enthalten, fehlen aber in einzelnen Teilauswertungen. Steht dort „Keine Vollständigkeitsprobleme erkannt", wurden bei den eingebauten Prüfungen keine Probleme erkannt; das garantiert keine vollständige Erfassung.

**Kleinstfallzahlen werden unterdrückt:** Vorschau und Downloads wenden den Schutz vor Kleinstfallzahlen an — Werte unterhalb der K-Anonymitäts-Schwelle Ihrer Einrichtung (Standard 5) werden entfernt, um Rückschlüsse auf einzelne Personen zu erschweren. Unterdrückung allein garantiert keine Anonymität. **Dargestellt** wird ein entfernter Wert je nach Format unterschiedlich: in der Vorschau als Gedankenstrich („—"), im CSV als leere Zelle (die Metadatenzeile am Dateianfang weist auf die Unterdrückung hin), im JSON als `null`, im XML als leeres Element. Gelegentlich fällt zusätzlich ein zweiter, größerer Wert weg — das ist beabsichtigt, sonst ließe sich der unterdrückte Wert zurückrechnen. Aus demselben Grund enthalten Vollständigkeitshinweise bei sehr kleinen Zahlen gar keine Ziffer mehr.

**Datenquelle: Live-Abfrage.** Unter der Vorschau steht, woher die Zahlen kommen. Vorschau und CSV/JSON/XML rechnen die Zahlen bei **jedem Aufruf neu** aus dem aktuellen Datenbestand; das gilt auch für die PDFs der anderen Berichte. Je nach Bericht sind das Ereignisse, Fälle oder Personen. Werte, die auf Ereignissen beruhen, erscheinen für Zeiträume, deren Ereignisse nach Ablauf der Löschfristen entfernt wurden, deshalb leer — anders als im Beispiel-Sachbericht-PDF, das aus den Monats-Auswertungen liest. Zahlen, die Fälle oder Personen selbst zählen (etwa „Beispiel: Fall-Kennzahlen“ oder die Neuaufnahmen in „Beispiel: Personen-Kennzahlen“), ändern sich durch das Löschen von Ereignissen nicht. In den Dateiformaten steht dieselbe Angabe maschinenlesbar: im CSV in der Metadatenzeile am Dateianfang, in JSON und XML als Feld `data_source` (Wert `live`).

> **Hinweis:** Jeder Download wird im Audit-Log protokolliert; die Vorschau nicht. Ein leerer Zeitraum sieht in der Vorschau aus wie eine Unterdrückung — prüfen Sie im Zweifel den gewählten Zeitraum.

**Berichtsdarstellung nach dem Schutz.** Die Anwendungsbetreuung kann für konfigurierbare Berichte Spalten auswählen und umordnen. Beim Beispiel **Ereignisse je Dokumentationstyp** kann sie ein Balkendiagramm für die Vorschau wählen. Gedankenstriche kennzeichnen Lücken durch unterdrückte Werte. **Daten als Tabelle** zeigt dieselben geschützten Zeilen. Berechtigte Personen erreichen verfügbare, ausgeblendete Berichte über die direkte Adresse. [Berichte je Einrichtung einstellen](admin-guide.md#berichte-je-einrichtung-einstellen).

### Freigaben (Leitung / Admin)

Der Reiter **Freigaben** zeigt keine Statistik, sondern die markierten Herausgaben Ihrer Einrichtung: Zeitpunkt, Artefakt, Format, Berichtszeitraum, Empfänger und Zweck. Die Anzeige umfasst **50 Einträge je Seite**, unabhängig vom gewählten Statistik-Zeitraum. Beim Reiterwechsel bleibt dieser Zeitraum erhalten.

**Als Herausgabe zählt** der erfolgreiche Download der internen Ereignisliste sowie eines Datensatz-Berichts als CSV, JSON, XML oder PDF mit Berichtszeitraum und Herausgabe-Markierung im Audit-Log. **Nicht erfasst** sind Berichtsvorschauen oder Weitergaben außerhalb der Anwendung, etwa weitergeleitete Dateien und Bildschirmfotos.

**Überschneidungswarnung:** Die Seite markiert nicht identische, überlappende Berichtszeiträume desselben Artefakts. Die registrierten Zähldimensionen bestimmen verwandte Berichte: Zur Ereignisfamilie gehören **Allgemeine Kennzahlen**, **Summe von Zahlenfeldern**, **Beispiel: Ereignisse je Dokumentationstyp**, **Beispiel-Sachbericht**, Monatsverlauf, Beratungsstunden, Spritzentausch-Bilanz, Hausverbots-Übersicht und Leistungsverteilung, einschließlich ihrer Kategorien und Teilpopulationen. **Personen-Kennzahlen** teilen zusätzlich die Personendimension mit den allgemeinen Kennzahlen; Fall-Kennzahlen gehören nicht zur Ereignisfamilie. Zwischen verwandten Berichten lösen auch identische Zeiträume eine Warnung aus. Die Beziehung bedeutet keine Gleichheit der Grundgesamtheiten oder Maßeinheiten und keinen vollständigen Schutz vor Rückrechnung über alle Berichte. Dateiformat und Empfänger ändern diesen Vergleich nicht; wiederholte Downloads desselben Berichts mit identischem Zeitraum bleiben ausgenommen. Ältere Einträge ohne Backend-Schlüssel werden nach Format, ersatzweise Ziel gruppiert. Geprüft wird gegen **alle noch protokollierten passenden Herausgaben** der Einrichtung, auch außerhalb der angezeigten Seite und jenseits von 500 Einträgen. Der Hinweis oben zählt nur betroffene Herausgaben auf der aktuellen Seite. `RELEASE_LOG_LIMIT = 500` ist der Standard eines Service-Aufrufs, weder die Seitengröße noch eine Grenze dieser Zeitraumprüfung.

Die Warnung verhindert keine Herausgabe. Überlappende Dateien können durch Differenzbildung unterdrückte Informationen offenlegen, auch ohne sichtbare Unterdrückung. Identische Zeiträume desselben Berichts sind vom Warnalgorithmus ausgenommen; bei verändertem Bestand oder Quellenstand können sie trotzdem unterschiedliche Inhalte liefern. Prüfen Sie Empfänger und mögliche Zusammenführung: Verschiedene Empfänger senken das Risiko nur unter der **organisatorischen Annahme**, dass sie die Dateien nicht zusammenführen; die Anwendung garantiert das nicht.

Tragen Sie als **Empfänger die Organisation**, nicht eine Ansprechperson ein. Empfänger und Zweck sind optional; je Feld sind höchstens 200 Zeichen erlaubt. Erkannte E-Mail-/Telefonmuster und typische Namenspaare werden vor dem Download abgewiesen. Die Prüfung ist heuristisch und erkennt nicht jede personenbezogene Angabe.

Die Liste enthält nur Einträge mit Herausgabe-Markierung; unmarkierte Exporte fehlen und werden nicht nachgetragen. Markierte Berichtsdateien sind von der normalen Audit-Löschfrist ausgenommen, Bildschirmabrufe nicht. Daraus folgt keine Zusage einer dauerhaft vollständigen Historie: Unmarkierte Einträge und Weitergaben außerhalb der Anwendung bleiben unsichtbar.

Weitere organisatorische Regeln stehen im [Admin-Handbuch § 8 „Herausgabe von Berichten“](admin-guide.md#herausgabe-von-berichten-was-sie-wissen-müssen), insbesondere zu kurzen Zeiträumen und dem Zusammenführen von Dateien aus unterschiedlichen Quellen.

### Löschanträge prüfen (Recht „Löschbestätigung“)

Wenn eine Fachkraft, Leitung oder Anwendungsbetreuung einen Kontakt einer Person der Kontaktstufe „Mit Zusatzangaben" löschen möchte, entsteht ein **Löschantrag**, der von einer zweiten Person mit dem Recht „Löschbestätigung“ genehmigt werden muss.

1. Offene Löschanträge sehen Sie unter `/deletion-requests/`.
2. Klicken Sie auf einen Antrag, um Begründung und verfügbare Angaben zum betroffenen Datensatz einzusehen. **Datensatz ansehen (neuer Tab)** öffnet das Ereignis, die Personenakte oder den Fall in einem neuen Tab; die Prüfseite bleibt im bisherigen Tab offen. Bei einer Zusammenführung gibt es je einen Link für die aufzulösende und die verbleibende Akte.
3. Klicken Sie auf **Genehmigen** oder **Ablehnen** und bestätigen Sie.

Die Prüfseite erweitert Ihre Leserechte nicht: Ereignisangaben und Links folgen der Sensibilität und Ihrer Rolle; Fallangaben und Falllinks sind erst ab Fachkraft sichtbar und setzen einen verfügbaren Fall einer aktiven, nicht gelöschten Person voraus. Nicht einsehbare, gelöschte oder nicht auffindbare Ziele erhalten einen neutralen Hinweis ohne Link; bei unsichtbaren Ereignissen fehlen auch Dokumentationstyp, Zeitpunkt und Pseudonym. Sie können den Antrag weiterhin anhand von Antragsteller:in und Begründung prüfen. Bei einem zurückgezogenen Antrag bleiben Links auf weiterhin einsehbare Ziele erhalten; der Rückzugshinweis bleibt sichtbar und eine Entscheidung ist nicht mehr möglich.

> **Wichtig:** Das Recht „Löschbestätigung“ wird unabhängig von der Rolle vergeben. Beim Anlegen eines Zugangs ist es für Leitung und Anwendungsbetreuung vorbelegt und abwählbar, für andere Rollen nicht; ohne das Recht kann auch eine Leitung nicht genehmigen. Eigene Anträge können Sie weder genehmigen noch ablehnen (4-Augen-Prinzip). Zur Vergabe siehe [Admin-Handbuch § 7.5](admin-guide.md#75-löschanträge-4-augen-prinzip).

Unabhängig von Ihrer Rolle: Als antragstellende Person können Sie Ihren eigenen Löschantrag selbst zurückziehen, solange er noch **ausstehend** ist. Unter `/deletion-requests/` erscheint an Ihrem eigenen ausstehenden Antrag neben dem Vier-Augen-Hinweis der Link **Zurückziehen**. Der Bestätigungsdialog sagt ausdrücklich: **Es wird nichts gelöscht — die Daten bleiben unverändert.** Danach ist jederzeit ein neuer Löschantrag für dasselbe Ziel möglich. Der Antrag bleibt für den Genehmiger-Pool in der Sektion **Zurückgezogen** sichtbar und der Rückzug wird mit dem Endstatus **Zurückgezogen** protokolliert.

---

## 8. PWA installieren und Offline arbeiten

Anlaufstelle kann wie eine native App auf dem Startbildschirm Ihres Smartphones oder Tablets installiert werden – ohne App Store.

### Auf Android (Chrome)

1. Öffnen Sie Anlaufstelle in Chrome.
2. Tippen Sie auf das Dreipunkt-Menü (⋮) oben rechts.
3. Wählen Sie **App installieren** oder **Zum Startbildschirm hinzufügen**.
4. Bestätigen Sie mit **Installieren**.

Die App erscheint nun als Symbol auf Ihrem Startbildschirm und öffnet sich ohne Browser-Adressleiste im Vollbildmodus.

### Auf iOS (Safari)

1. Öffnen Sie Anlaufstelle in Safari.
2. Tippen Sie auf das Teilen-Symbol (Quadrat mit Pfeil nach oben).
3. Scrollen Sie in der Aktionsliste nach unten und wählen Sie **Zum Home-Bildschirm**.
4. Vergeben Sie ggf. einen Namen und tippen Sie auf **Hinzufügen**.

### Auf Desktop (Chrome / Edge)

1. Öffnen Sie Anlaufstelle im Browser.
2. In der Adressleiste erscheint rechts ein Installations-Symbol (Bildschirm mit Pfeil).
3. Klicken Sie darauf und bestätigen Sie mit **Installieren**.

Die installierte App verhält sich wie ein normales Programm und ist über das Startmenü oder den Desktop erreichbar.

> **Hinweis:** Die App ist eine **Progressive Web App (PWA)**. Für den Streetwork-Einsatz steht jetzt ein **Offline-Modus** zur Verfügung (siehe unten) — Sie können Ereignisse auch ohne Internetverbindung erfassen und später synchronisieren.

> **Firefox (Android):** Firefox bietet zwar "Installieren" an, die App öffnet sich aber immer mit Adressleiste. Für den echten App-Modus ohne Adressleiste verwenden Sie **Chrome, Edge oder Samsung Internet** (Android) bzw. **Safari** (iOS).

### Offline-Erfassung (Streetwork)

**Aufbewahrungssperren bei der Offline-Arbeit.** Das Dossier und die Listen zeigen den zuletzt geladenen Schutz von Personen, Fällen, Kontakten und Aufgaben. Wird eine Sperre vor dem Speichern bekannt, bleibt Ihre Eingabe im geöffneten Formular sichtbar. Lassen Sie das Formular geöffnet. Sobald die Sperre aufgehoben und das Dossier aktualisiert ist, können Sie bei unverändertem Datensatz weiterarbeiten.

Lehnt der Server eine bereits lokal gespeicherte Änderung beim Abgleich wegen einer Sperre ab, bleibt der Entwurf auf dem Gerät. Öffnen Sie `/offline/conflicts/` und prüfen Sie den Hinweis unter **Nicht übertragbar**. Wählen Sie **Erneut versuchen** erst, wenn die Sperre aufgehoben wurde. **Verwerfen** entfernt Ihre lokale Änderung.

**Offline-Aufgaben.** Die Personenakte und die Einrichtung werden getrennt abgeglichen. Bei aktuellen Kopien findet der Filter nach Konto-ID auch lokale Aufgaben nur über sichtbare Konten. Wählen Sie unter „Zugewiesen an“ die Option „Alle“, um auch Aufgaben mit verborgener Zuweisung zu sehen. Bereits geöffnete Akten und Formulare können noch alte Namen zeigen. Prüfen Sie nach einem Rollenwechsel die Zuweisung online.

In der Aufgabenanlage unter `/workitems/new/` sind die lokal vorbereiteten Dokumentationstypen mit ihren Feldern auswählbar. Erfassen Sie Details in den vorgesehenen Feldern. Der Titel wird unverschlüsselt gespeichert.

„Letzter Kontakt“ in Personenliste und Offline-Bundle sowie die Reihenfolge der Personenauswahl berücksichtigen nur nicht gelöschte Kontakte, deren Dokumentationstyp für die eigene Rolle sichtbar ist. Ohne sichtbaren Kontakt bleibt der Wert leer. Auch Kontakte vor dem 90-Tage-Fenster der Bundle-Ereignisliste zählen für diesen Wert.

Personen im Papierkorb sowie inaktive oder bereits anonymisierte Personen können nicht erneut als Offline-Bundle abgerufen werden, auch nicht mit einer bedingten Anfrage. Ein offener Löschantrag allein sperrt den Abruf nicht; nach Wiederherstellung einer weiterhin aktiven Person ist er wieder möglich. Lehnt der Server die Mitnahme ab, weil die Person nicht mehr verfügbar ist, entfernt die Anwendung eine auf dem Gerät vorhandene Kopie sofort. Warten zu dieser Person noch nicht übertragene Änderungen, bleiben Kopie und Änderungen zunächst erhalten.

**Demo-Einstieg** (#2511): Nach „Demo starten“ wird nur im Demo-Modus (`DEMO_MODE`) der Offline-Schlüssel aus dem öffentlich bekannten Demo-Passwort und dem kontospezifischen Server-Salt abgeleitet; die absolute Höchstdauer gilt auch hier. Beim Start sowie beim Bereichs- und Rollenwechsel fordert der Server per `Clear-Site-Data` die Löschung des alten Browserspeichers an; die Zielseite leitet danach den neuen Schlüssel ab. Bei einem abweichenden Kontopasswort wird der Start vor dieser Löschung mit einem sichtbaren Fehler abgewiesen; Fehler beim Salt-Abruf oder bei der Ableitung erscheinen ebenfalls sichtbar. Wird die Vorbereitung durch einen Seitenwechsel unterbrochen, versucht die nächste angemeldete Seite sie erneut; ein Demo-Neustart ist dafür nicht nötig. Ein bereits vorhandener gültiger Schlüssel wird bestätigt, ohne ihn neu abzuleiten oder seine Laufzeit zu verlängern. Das Kontopasswort wird dabei nicht zurückgesetzt. Die Demo enthält synthetische Daten; das bekannte Passwort bietet keine Vertraulichkeit gegenüber anderen Demo-Besuchern.

**Offline-Schlüssel und Widerrufsprüfung** (#2528). Der aus Passwort und Server-Salt abgeleitete non-extractable `CryptoKey` bleibt in der Browser-IndexedDB gespeichert und übersteht Tab-, Browser- und Geräteneustart. „Non-extractable“ verhindert den Export über WebCrypto; der Schutz des gespeicherten Schlüssels gegen Zugriff auf das Browserprofil hängt an **Geräteverschlüsselung und Bildschirmsperre**, die für Offline-Geräte verpflichtend sind. Beim Ableiten wird eine absolute Frist eingefroren: `session_absolute_hours` der Einrichtung (Vorgabe 12 Stunden). Aktivität und Navigation verlängern sie nicht. Die Anwendung prüft beim Laden, vor Entschlüsselung/Speicherung/Replay, bei Tab-Rückkehr und im 60-Sekunden-Intervall. Am Ablauf entzieht sie den Schlüssel und zeigt „Offline-Schlüssel abgelaufen — bitte online anmelden“; ungesendete Arbeit bleibt verschlüsselt erhalten und wird nach erneutem Online-Login mit unverändertem Passwort und Salt wieder lesbar. Das Leerlauffenster gilt zusätzlich. Fehlende oder ungültige Ablaufdaten sperren den Zugriff; Bundles ohne gültiges `expiresAt` gelten als abgelaufen. Ein beobachteter Rücksprung der Geräteuhr sperrt den Schlüssel; eine manipulierbare Geräteuhr bleibt dennoch ein Restrisiko. Bei ausgeschalteter Anwendung erfolgt kein Schlüsselentzug per Fernlöschung.

Meldet die Widerrufsliste einen HTTP-/Netz-/Verarbeitungsfehler (auch 500/429) oder liefert sie eine ungültige Antwortstruktur, bleiben Queue- und Edit-Replay ausgesetzt: „Synchronisation wartet auf Widerrufsprüfung“. Der Sperrzustand wird in der lokalen IndexedDB gespeichert. Zusätzlich braucht jeder Replay-Lauf eine eigene frische, strukturell gültige, erfolgreich angewandte und persistierte Widerrufsprüfung; eine bereits erteilte Freigabe erlaubt keinen weiteren Lauf und keinen anderen Tab, auch wenn Metadatenschreiben und Ersatzlöschung gleichzeitig scheitern. Fehlende oder unlesbare Metadaten sperren den Replay; auch nach einem Lesefehler ist eine neue erfolgreiche Prüfung nötig. Der nächste Sync-Lauf prüft erneut, ebenso ein direktes Speichern aus der Offline-Akte. Bei fehlgeschlagener Prüfung bleibt ungesendete Arbeit verschlüsselt erhalten. Die bestehenden Idempotenz-Schlüssel bleiben erhalten, und die Server-Gates (422 für widerrufene Personen, 409 für Statuskonflikte) bleiben verbindlich. Geräteverschlüsselung ersetzt diese Server-Prüfungen nicht.

Für Einsätze ohne verlässliche Internetverbindung — etwa bei aufsuchender Arbeit — können Sie Anlaufstelle im Offline-Modus nutzen.

**Vor dem Einsatz (online):**

1. Öffnen Sie die Personenliste.
2. Tippen Sie bei jeder gewünschten Person in der Spalte **„Offline"** auf **„Mitnehmen"** — oder auf der Detailseite der Person auf **„Offline mitnehmen"**. Pseudonym, Stammdaten und die letzten Ereignisse werden dann verschlüsselt für die Offline-Nutzung auf Ihr Gerät geladen; ein Badge **„Lokal verfügbar"** bestätigt es. Maximal 20 Personen gleichzeitig.
   **„Alle offline mitnehmen"** über der Liste nimmt die angezeigten Personen auf einmal mit und überspringt nur die, deren Kopie ohne Netz nutzbar ist.
3. Achten Sie auf die Kennzeichnung **„Aktualisierung nötig"**: Die gespeicherte Kopie dieser Person lässt sich ohne Netz nicht öffnen, etwa nach einem Update der Anwendung oder nach Ablauf der 48 Stunden. Nehmen Sie die Person erneut mit. Das geht auch, wenn bereits 20 Personen mitgenommen sind; noch nicht übertragene Änderungen bleiben erhalten. Meldet die Anwendung ein Rate-Limit, bleibt die Kennzeichnung stehen, bis ein späterer Versuch gelingt.
4. Eine Übersicht über Ihre mitgenommenen Personen finden Sie jederzeit unter **„Personen"** (`/clients/`) — diese Ansicht funktioniert auch offline (siehe unten).

**Während des Einsatzes (offline):**

- **Personen, Aufgaben und Zeitstrom bleiben an ihrer gewohnten Adresse verfügbar:** Die **Personenliste** (`/clients/`), die **Aufgabenliste** (`/workitems/`) und der **Zeitstrom** (`/timeline/`) rendern offline denselben lokalen Ausschnitt wie online — aus Ihren mitgenommenen Personen zusammengestellt, in gewohnter Optik. Die Aufgabenliste und der Zeitstrom zeigen dabei auch **anonyme bzw. personlose Einträge** (Standalone-Aufgaben, Kontakte ohne Personenbezug), klar als solche markiert; der Zeitstrom ist bewusst als „lokale Chronik" gekennzeichnet — er zeigt nur die offline verfügbaren Vorgänge, nicht die vollständige Historie der Einrichtung. Startet die installierte App ohne Netz an `/`, öffnet sie ebenfalls die lokale Chronik. Eine separate Offline-Startseite brauchen Sie dafür nicht mehr. Die Offline-Aufgabenliste nennt wie die Online-Liste je Aufgabe die ID, offline in voller Länge und ohne Link.
- Öffnen Sie eine mitgenommene Person wie gewohnt über ihre Detailseite — die Ansicht bleibt an der **normalen Adresse** und wird aus dem verschlüsselten Offline-Speicher aufgebaut. Der Kopf zeigt den lokalen Datenstand. Vollständige Fallakten und Dateien sind online verfügbar.
- **Zeitstrom offline filtern.** Wählen Sie Datum und Dokumentationstyp für den lokalen Ausschnitt. Die Strichliste zeigt den letzten bestätigten Serverstand und die wartenden oder abgelehnten Zählungen im jeweiligen Zeitfenster; ein offline gezählter Strich steht auf seiner Kachel als „+1 wird gesendet“.
- **Personen offline finden.** Die Kopfsuche durchsucht die Pseudonyme der mitgenommenen Personen. Deaktivierte Personen erscheinen offline wie online nicht, und über der Liste steht die Zahl der Treffer. Kontaktstufe, Altersgruppe und Sortierung funktionieren auf diesem Vorrat; die Reihenfolge entspricht der Online-Liste (Wörterbuchfolge nach deutschen Regeln, auch in der Personenauswahl der Offline-Formulare). Eine Suche aus der geöffneten Adresse bleibt beim Rückweg aus dem Dossier erhalten. Neu eingegebener Offline-Suchtext bleibt im geöffneten Tab. Bei einer persönlichen Ansicht oder einem Feldfilter können Sie **Lokalen Bestand anzeigen** wählen. Damit öffnen Sie die Personenliste mit den lokal verfügbaren Filtern.
- **Offline navigieren.** Die Seitenleiste und die mobile Navigation zeigen dieselben Einträge an denselben Stellen wie online, auch **Übergabe**, und markieren den aktuellen Bereich. Der Kopf der Seitenleiste nennt Ihre Einrichtung aus den vorbereiteten Daten. Unter **Neu erstellen** erscheinen die Aktionen, für die Ihre Berechtigung und die vorbereiteten Daten ausreichen. Weitere Ziele öffnen wieder, sobald der Server erreichbar ist. Die Kopfzeile zeigt die Offline-Ansicht, einen Serverausfall und wartende Änderungen an; am Telefon stehen dort wie online auch Rücklink und Seitenüberschrift. Zeitpunkte im Dossier und in der Personenliste erscheinen im selben Format wie online.
- **Später deaktivierte Personen.** Wird eine mitgenommene Person später deaktiviert oder anonymisiert, entfernt die App sie bei der nächsten Prüfung mit Netz vom Gerät, auch mit ihren noch nicht übertragenen Änderungen; ohne Netz verschwindet sie spätestens nach 48 Stunden, wenn die mitgenommenen Daten ablaufen.
- **Aufgaben offline filtern und bearbeiten:** Die Aufgabenliste gruppiert lokal verfügbare Aufgaben nach **Offen**, **In Bearbeitung** und **Erledigt**. Sie können nach Typ, Priorität, Zuweisung, Fälligkeit und Status filtern. Öffnen Sie eine Aufgabe über ihren Titel, um sie mit der nötigen Bearbeitungsberechtigung zu ändern. Das gilt auch für Aufgaben ohne Personenzuordnung. **Aufgaben** führt zur gefilterten Liste zurück. Berechtigte können den Status direkt in der Liste ändern. Hat jemand dieselbe Aufgabe inzwischen online geändert, erscheint die lokale Änderung unter **Nicht übertragene Änderungen** zur Prüfung.
- Sie können **neue Ereignisse erfassen** (über **„Kontakt dokumentieren"**) und **bestehende bearbeiten**; die Einträge werden verschlüsselt lokal gespeichert (AES-GCM-256; der Schlüssel wird aus Ihrem Passwort abgeleitet) und bei Verbindung automatisch gesendet. **Datei-Anhänge** können offline nicht erfasst werden — reichen Sie sie nach, sobald Sie online sind.
- **Erfassung überall offline:** Sie müssen dafür **kein Dossier mehr geöffnet** haben. Tippen Sie offline im **„+"-Menü** auf **„Kontakt dokumentieren"** bzw. **„Aufgabe erstellen"** (oder öffnen Sie die Formulare `/events/new/` / `/workitems/new/` direkt) — es öffnet sich **an der gewohnten Adresse** eine echte Erfassungsmaske: Dokumentationstyp wählen, optional eine „offline mitgenommene" Person zuordnen, speichern. Der Eintrag wird verschlüsselt lokal abgelegt und beim nächsten Netzkontakt automatisch gesendet. Ist ein online geöffnetes Kontakt- oder Aufgabenformular beim Speichern ohne Verbindung, speichert es den Eintrag ebenso lokal; die Statuszeile meldet dann „Offline gespeichert – wird beim nächsten Online-Kontakt synchronisiert.“ Danach ist das Formular abgeschlossen: Felder und Speichern-Schaltflächen sind gesperrt, und über **„Weitere Erfassung"** bzw. **„Weitere Aufgabe"** öffnen Sie ein leeres Formular.
- **Kontakte ohne Personenbezug** (anonyme Kontakte) und **Aufgaben ohne Person** (Standalone) lassen sich damit jetzt **auch offline neu beginnen** — wählen Sie im Personen-Auswahlfeld **„— ohne Person —"**. Erfordert der gewählte Dokumentationstyp eine Kontaktstufe, ist „ohne Person" deaktiviert; ordnen Sie dann eine mitgenommene Person zu (der Server prüft die Kontaktstufe beim Synchronisieren erneut).
- **Aufgaben werden vor dem lokalen Speichern geprüft:** Der Titel darf nach Entfernen äußerer Leerzeichen nicht leer sein und höchstens 200 Zeichen enthalten. Die Wiedervorlage darf nicht nach der Fälligkeit liegen. Feldfehler lassen die Eingaben im Formular; korrigieren Sie sie vor dem Speichern. Lokal gespeicherte Aufgaben warten weiterhin auf die Synchronisation und die Prüfung durch den Server.
- **Aufgaben-Erfassung ist Fachkräften vorbehalten.** Öffnen Sie als Assistenz offline die Aufgaben-Maske, sehen Sie statt der Felder einen Hinweis — so entsteht kein Eintrag, der beim Senden ohnehin abgelehnt würde.
- Ist für die Offline-Erfassung **noch nichts vorbereitet** (die Einrichtung wurde nie online geöffnet, der lokale Cache ist leer, oder die installierte App ist noch nicht aktualisiert), zeigt die Maske einen kurzen Hinweis **„einmal online öffnen"** statt der Formularfelder.
- **`/offline/` ist ein technischer Fallback**, kein Einstiegspunkt mehr: Die Seite „Keine lokale Ansicht verfügbar" erscheint ausschließlich, wenn für die aufgerufene Adresse **keine** lokale Ansicht vorliegt (z. B. eine unbekannte URL, oder die App wurde noch nicht auf den aktuellen Stand aktualisiert) — mit Links zur Personenliste, den Aufgaben und zum Zeitstrom sowie „Erneut versuchen".
- In der Oberfläche sehen Sie einen Hinweis, dass Sie offline arbeiten und wie viele Einträge noch auf die Synchronisation warten.
- **Modul „Personen“ ausgeschaltet.** Bereits offline erfasste Kontakte mit Personenbezug werden weiter als wartende Änderungen gezählt. Zeitstrom und Personenakte blenden sie aus. Lehnt der Server die Übertragung dauerhaft ab, finden Sie den Eintrag unter **Nicht übertragbar**.

**Zurück im Netz:**

- Sobald das Gerät wieder online ist, wird die Warteschlange **automatisch synchronisiert**. Die offline erfassten Ereignisse landen auf dem Server und sind dort für das Team sichtbar.

**Konflikte auflösen:**

Wurde ein Ereignis gleichzeitig online (durch jemand anderen) und offline (durch Sie) bearbeitet, zeigt Anlaufstelle beim Synchronisieren einen **Side-by-Side-Diff** mit drei Auswahlmöglichkeiten:

- **Meine Version behalten** — Ihre offline erfasste Änderung gewinnt.
- **Server-Version übernehmen** — die Online-Änderung gewinnt, Ihre offline-Version wird verworfen.
- **Manuell mergen** — Sie entscheiden Feld für Feld, welche Inhalte übernommen werden. Enthält Ihre Fassung ein Feld nicht, ist „Server“ vorausgewählt.

„Meine Version behalten“ und „Manuell mergen“ prüfen vor der Übertragung die Widerrufsliste erneut im selben exklusiven Lauf. Scheitert diese Prüfung oder ihre lokale Speicherung, bleibt das Formular bedienbar und zeigt „Synchronisation wartet auf Widerrufsprüfung“; die Auswahl bleibt verschlüsselt gespeichert. Ein erneuter Klick prüft frisch und überträgt erst nach gültiger, erfolgreich gespeicherter Freigabe. Hat die neue Liste den lokalen Datensatz entfernt, wird er nicht übertragen und der Dialog bittet darum, die Konfliktübersicht neu zu laden.

**Konflikte und nicht übertragbare Einträge verwalten:**

Unter **`/offline/conflicts/`** sehen Sie alle Einträge, die eine Entscheidung erfordern — die Seite öffnet sich auch ohne Netzverbindung (#1396). Zwei Bereiche:

- **„Wartet auf Entscheidung"** — offene Konflikte; ein Klick führt zum Side-by-Side-Diff oben.
- **„Nicht übertragbar"** — Einträge, die dauerhaft nicht gesendet werden konnten, jeweils mit Grund (z. B. auf dem Server gelöscht, Zugriff entzogen, vom Server als ungültig abgelehnt, keine Berechtigung). Bei „Vom Server als ungültig abgelehnt“ nennt die Zeile unter **Abgelehnte Felder** die betroffenen Felder mit ihrem technischen Namen und Fehlercode, etwa wenn ein offline gewählter Fall nicht mehr zugeordnet werden darf. **Erneut versuchen** schickt einen offline neu angelegten Eintrag wieder als Neuanlage, auch wenn er zwischenzeitlich abgelehnt wurde, weil ein Modul ausgeschaltet war. Sie können diese Einträge **erneut versuchen** oder **verwerfen** — Ereignisse, Aufgaben und Formulare lassen sich vorher **exportieren**, um den Inhalt nicht zu verlieren.
- **Ausgefülltes Feld entfallen** (#3352) — Steht ein offline ausgefülltes Feld beim Senden nicht mehr zur Verfügung, etwa weil die Anwendungsbetreuung es deaktiviert oder durch ein Feld anderer Art ersetzt hat, nimmt der Server den Eintrag nicht an. Er bleibt vollständig auf dem Gerät und steht mit dem Feldnamen unter **Nicht übertragbar**. **Exportieren** speichert den Inhalt als lesbare Textdatei, **Ohne den Wert speichern** sendet den übrigen Eintrag und entfernt den Inhalt der genannten Felder vom Gerät, **Verwerfen** löscht nach einer Rückfrage den ganzen Eintrag. Wird das Feld wieder angeboten, genügt **Erneut versuchen**. Dasselbe gilt, wenn Sie den gespeicherten Wert eines solchen Felds offline geleert haben, und für **Abrechenbar**, wenn das Modul Zeitbudget inzwischen ausgeschaltet ist (#3386).
- **Feld eines Kontakts hat einen anderen Typ** (#3386) — Kann ein Feld die Angabe aus Ihrem Entwurf nicht mehr aufnehmen, etwa Text in einem Zahlenfeld, bleibt es im Bearbeitungsformular leer. Darunter steht „Dieses Feld kann Ihre frühere Angabe nicht mehr aufnehmen. Sie bleibt im Entwurf, bis Sie hier etwas eintragen:“ mit der Angabe. Tragen Sie nichts ein, lehnt der Server den Kontakt ab, und er steht mit dem Feldnamen unter **Nicht übertragbar**.
- **Feld fehlte beim Bearbeiten** (#3374) — War ein Feld nicht verfügbar, als Sie den Kontakt offline bearbeitet haben, bleibt sein Wert auf dem Server beim Übertragen erhalten. Öffnen Sie eine abgelehnte Änderung erneut und bietet das Formular das Feld nun an, steht darunter: „Der gespeicherte Wert ist auf diesem Gerät nicht bekannt. Er bleibt erhalten, wenn Sie das Feld leer lassen.“ Der Satz erscheint unabhängig davon, ob ein Wert gespeichert ist; Ihr Eintrag ersetzt ihn. Zum Leeren eines solchen Felds bearbeiten Sie den Kontakt online.
- **Einrichtung oder Rolle geändert** (#3361) — Ändert die Verwaltung die Einrichtung oder die Rolle Ihres Kontos, werden Sie überall abgemeldet. Was Sie bis dahin offline erfasst und nicht übertragen haben, ist danach endgültig verloren. Nach der nächsten Anmeldung steht für jeden dieser Einträge eine Zeile unter **Nicht übertragbar**: mit Zeitpunkt, Art und Grund, aber ohne Inhalt. Erfassen Sie ihn bei Bedarf neu und entfernen Sie die Zeile mit **Verwerfen**.
- **Ein anderes Konto am selben Gerät** (#3361) — Meldet sich nach einer Sperre ein anderes Konto an, bleiben Ihre nicht übertragenen Einträge verschlüsselt auf dem Gerät. Das andere Konto kann sie weder lesen noch senden oder verwerfen; seine Anzeige zählt sie höchstens mit. Nach Ihrer nächsten Anmeldung sind sie wieder da und werden übertragen. Meldet sich das andere Konto über **Logout** ab oder ändert es an diesem Gerät sein Passwort, löscht das jedoch alle Offline-Daten auf dem Gerät, auch Ihre. In v0.99.17 ist noch ein Fehler offen (#3397), durch den ungesendete Einträge ohne vorheriges Abmelden unter dem falschen Konto gespeichert werden oder verloren gehen können; übertragen Sie deshalb auf gemeinsam genutzten Geräten vor dem Wechsel Ihre Einträge und [melden Sie sich ab](#abmelden).
- **In einer anderen Einrichtung erfasst** (#3361) — Der Server speichert einen Eintrag nur in der Einrichtung, in der er erfasst wurde. Gehört er zu einer anderen, steht er mit diesem Grund unter **Nicht übertragbar**. Dort kann er bereits angekommen sein, wenn die Übertragung unterbrochen wurde. Sie können ihn **exportieren** oder **verwerfen**; **Erneut versuchen** entfällt.
- **Aufgabe ohne Angabe der Einrichtung** (#3361) — Eine offline erfasste Aufgabe ohne Person und ohne Dokumentationstyp lässt sich nur über die gespeicherte Angabe ihrer Einrichtung zuordnen. Fehlt diese Angabe, steht die Aufgabe einmal zur Entscheidung unter **Nicht übertragbar**: **In dieser Einrichtung speichern**, **Exportieren** oder **Verwerfen**. Ohne Ihre Entscheidung wird sie nicht gespeichert.

> **Wichtig — Datenverlust vermeiden:** **Logout** und **Passwort-Änderung** löschen die lokal gespeicherten Offline-Daten — synchronisieren Sie daher **immer zuerst**, bevor Sie sich abmelden oder Ihr Passwort ändern. Bei längerer Inaktivität wird der Offline-Zugriff aus Sicherheitsgründen **gesperrt**; nach erneuter Anmeldung sind noch nicht synchronisierte Einträge wieder verfügbar. Das bloße **Schließen des Tabs** löscht dagegen nichts. Haben Sie beim Passwort-Ändern noch nicht synchronisierte Einträge, warnt Anlaufstelle Sie vor dem Absenden mit der Anzahl der betroffenen Einträge. Synchronisieren Sie auch, bevor Ihre **Einrichtung oder Rolle** geändert wird oder **ein anderes Konto** das Gerät benutzt.

> **Anmeldung während der Übertragung erforderlich:** Verlangt der Server beim Synchronisieren eine erneute Anmeldung, die Bestätigung des zweiten Faktors oder einen Passwortwechsel, gilt das **nicht** als gespeichert — die Übertragung pausiert, alle noch nicht übertragenen Einträge bleiben unverändert auf Ihrem Gerät, und die Offline-Ansicht weist mit der Anzahl darauf hin. Melden Sie sich erneut an; danach läuft die Übertragung ohne doppelte Einträge weiter. **Ausnahme Passwortwechsel:** Verlangt der Server einen Passwortwechsel, lassen sich die Einträge vorher nicht übertragen, und der Wechsel löscht die lokal gespeicherten Offline-Daten (siehe oben) — sichern Sie deren Inhalte, bevor Sie das neue Passwort bestätigen. Der Hinweis in der App sagt das in diesem Fall ausdrücklich.

> **Keine Datei-Anhänge offline:** Ereignisse mit Datei-Anhängen können offline **nicht** gespeichert werden. Aus Sicherheitsgründen werden keine unverschlüsselten Datei-Blobs im Browser abgelegt. Erfassen Sie in diesem Fall zuerst das Ereignis ohne Datei und hängen Sie die Datei nach, sobald Sie wieder online sind.

---

## 9. Rollen und Berechtigungen

Anlaufstelle unterscheidet fünf Rollen. Ihre Rolle wird von der Anwendungsbetreuung Ihrer Einrichtung festgelegt.

> **Zielgruppe dieses Abschnitts:** die **praktische** Sicht — was Sie im Arbeitsalltag mit Ihrer Rolle tun dürfen. Die fachliche Begründung des Modells steht im [Fachkonzept (Role — Die Rolle)](fachkonzept-anlaufstelle.md#role--die-rolle), die technischen Details (DB-Werte, RLS-Scoping) in der [FAQ § C](faq.md#die-fünf-rollen), das Anlegen und Verwalten von Rollen im [Admin-Guide § 2.4](admin-guide.md#rollenbeschreibung).

### Rollenübersicht

| Rolle | Anzeigename | Kurzbeschreibung |
|---|---|---|
| `assistant` | Assistenz | Eingeschränkte Erfassung; Personen beider Kontaktstufen einsehen, Zusatzfelder nur bei wirksamer Sensibilität „Normal“; keine erhöhten Standard-Notizen der Person |
| `staff` | Fachkraft | Standardrolle für Mitarbeitende in der Dokumentation |
| `lead` | Leitung | Alle Fachkraft-Funktionen plus Auswertungen und Leitungsaufgaben |
| `facility_admin` | Anwendungsbetreuung | Vollzugriff auf alle Bereiche und Einstellungen **Ihrer Einrichtung** (Audit-Log, DSGVO-Paket, Benutzerverwaltung) |
| `super_admin` | Systemadministration | Träger-/Hosting-Konzept: facility-übergreifend, Bootstrap-Tools, getrennter `/system/`-Bereich. **In der normalen Fach-UI nicht sichtbar** — Endnutzer interagieren nicht mit ihm. |

> **Hinweis:** Die Systemadministration (`super_admin`) ist eine Hosting-/Träger-Rolle. Sie hostet die Installation und legt die erste Einrichtung sowie die erste Anwendungsbetreuung an — beides in der Django-Adminoberfläche (`/admin-mgmt/`); der `/system/`-Bereich zeigt Organisation und Einrichtungen nur an. Im fachlichen Tagesgeschäft begegnen Sie ihr in der Regel nicht — beide Bereiche sind Ihnen als facility-gebundener User nicht zugänglich.

### Was darf wer?

Tabelle nur für die vier facility-gebundenen Rollen — `super_admin` ist hier ausgeklammert, weil er nicht im Fach-UI arbeitet:

| Funktion | Assistenz | Fachkraft | Leitung | Anwendungsbetreuung |
|---|---|---|---|---|
| Zeitstrom / Startseite einsehen | Ja | Ja | Ja | Ja |
| Ereignisliste filtern und aufklappen (auch fremde Erfassungen) | Ja (Normal) | Ja (bis Erhöht) | Ja (auch Hoch) | Ja (auch Hoch) |
| Fallfilter und Fallanzeige in der Ereignisliste | Nein | Ja | Ja | Ja |
| Anonyme Kontakte dokumentieren | Ja | Ja | Ja | Ja |
| Kontakte zu Personen der Stufe „Nur Pseudonym" dokumentieren | Ja | Ja | Ja | Ja |
| Personen einsehen und suchen | Ja (beide Kontaktstufen) | Ja | Ja | Ja |
| Personen anlegen und bearbeiten | Nein | Ja | Ja | Ja |
| Zusatzfelder an Personen einsehen | Nur wirksam „Normal“ | Bis wirksam „Erhöht“ | Alle Stufen | Alle Stufen |
| Erhöhte Standard-Notizen der Person einsehen | Nein | Ja | Ja | Ja |
| Eigene Ereignisse bearbeiten | Ja | Ja | Ja | Ja |
| Fremde Ereignisse bearbeiten | Nein | Ja | Ja | Ja |
| WorkItems erstellen und bearbeiten | Nein | Ja | Ja | Ja |
| Suche verwenden | Ja | Ja | Ja | Ja |
| Statistik und Export | Nein | Nein | Ja | Ja |
| Personendaten exportieren (Art. 15 / 20 DSGVO) | Nein | Nein | Ja | Ja |
| DSGVO-Dokumentationspaket herunterladen | Nein | Nein | Nein | Ja |
| Löschanträge stellen | Nein | Ja | Ja | Ja |
| Löschanträge genehmigen | Nur mit Löschbestätigung | Nur mit Löschbestätigung | Nur mit Löschbestätigung | Nur mit Löschbestätigung |
| Pseudonyme ändern / Kontaktstufe hochsetzen | Nein | Ja | Ja | Ja |
| Kontaktstufe „Mit Zusatzangaben“ herabsetzen | Nein | Nein | Ja | Ja |
| Audit-Log einsehen (eigene Einrichtung) | Nein | Nein | Nein | Ja |
| Fallmanagement (Fälle, Episoden, Ziele) | Nein | Ja | Ja | Ja |
| Fälle schließen / wiedereröffnen | Nein | Nein | Ja | Ja |
| Benutzer und Einstellungen verwalten | Nein | Nein | Nein | Ja |

Die wirksame Sensibilität ist die höhere Stufe aus Dokumentationstyp und Feld. Die Feldverschlüsselung ist davon unabhängig.

> **Hinweis:** Der Zugriff ist immer auf die eigene Einrichtung beschränkt. Mitarbeitende einer Einrichtung können keine Daten anderer Einrichtungen derselben Organisation sehen — auch die Anwendungsbetreuung (`facility_admin`) sieht nur die eigene Einrichtung.

### Audit-Log (nur Anwendungsbetreuung)

Das Audit-Log (`/audit/`) protokolliert automatisch sicherheitsrelevante Aktionen: Anmeldungen, das Öffnen der Detailseite oder der Personenseite unter Betroffenenrechte einer Person mit Zusatzangaben (`VIEW_QUALIFIED`, einmal je Seitenaufruf), Exporte, Löschungen und Stufenwechsel. Es kann nicht verändert werden und dient der Nachvollziehbarkeit im Sinne der DSGVO. Zugriff hat die Anwendungsbetreuung (`facility_admin`) für die eigene Einrichtung.

---

## 10. Fallmanagement

Nicht jeder Kontakt mit einer Person steht für sich allein. Wenn die Zusammenarbeit mit einer Person über einen längeren Zeitraum läuft – z. B. ein Beratungsprozess, eine Krisenbegleitung oder eine Wohnungsvermittlung – können Sie diese Arbeit in einem **Fall** bündeln.

Ein Fall bündelt thematisch zusammengehörige Kontakte. Das Fallmanagement ist eingeschaltet, solange die Anwendungsbetreuung das Modul **Fälle** nicht ausschaltet. **Episoden** und **Wirkungsziele** erscheinen in der Fallakte, wenn das jeweilige Modul eingeschaltet ist.

> **Zugriff:** Fallmanagement steht **Fachkräften**, **Leitungen** und **Administratoren** zur Verfügung. Assistenzen haben keinen Zugriff.

**Zeitbudget.** Das Zeitbudget steht nur zur Verfügung, wenn die Anwendungsbetreuung unter **Verwaltung → Einstellungen → Module** das Modul **Zeitbudget** (unter **Fälle**) eingeschaltet hat; ab Werk ist es aus. Dann hinterlegen Sie beim Anlegen oder Bearbeiten eines Falls ein Soll in Stunden und Minuten, mindestens eine Minute und höchstens 10.000 Stunden. Die Fallakte zeigt Soll, Ist und Rest in Stunden und Minuten, etwa „1 Std. 15 Min.“; ein überschrittenes Budget steht als Rest mit Minuszeichen da. Sie nennt außerdem die Zahl der Kontakte ohne Dauerangabe. Ist und Rest beruhen auf den Kontakten, die Ihre Rolle sehen darf; Fachkraft und Leitung können deshalb verschiedene Werte sehen. Ein Kontakt, dessen Dauerfeld Ihre Rolle nicht sehen darf, zählt als Kontakt ohne Dauer. Ein geschlossener Fall ist schreibgeschützt, auch sein Budget; öffnen Sie den Fall wieder, um das Budget zu ändern.

Budgets lassen sich in offenen Fällen ohne Aufbewahrungssperre ändern.

Die Liste zeigt **Soll**, **Ist** und **Rest** wie die Fallakte in Stunden
und Minuten, dazu den Budgetstand. Filtern
Sie nach geplanten, fast aufgebrauchten oder überschrittenen Budgets.
Die Auslastung lässt sich auf- oder absteigend sortieren.

[Zeitbudget in der Fallakte](screenshots/zeitbudget-fallakte.webp) · [Budgetstände in der Fallliste](screenshots/zeitbudget-fallliste.webp).

### Fallliste

1. Navigieren Sie zu **Fälle** (`/cases/`).
2. Sie sehen eine Tabelle aller Fälle Ihrer Einrichtung, sortiert nach Erstellungsdatum (neueste zuerst). Neben der Überschrift steht die Gesamtzahl, zum Beispiel „12 Fälle“.
3. **Suche:** Geben Sie im Suchfeld der Kopfzeile einen Titel ein – die Liste filtert sich automatisch während der Eingabe. Ein eigenes Suchfeld hat die Fallliste nicht mehr.
4. **Status-Filter:** Wählen Sie in der Leiste über der Liste „Offen", „Geschlossen" oder „Alle Status", um die Anzeige einzuschränken.

Im **Filter-Panel** wählen Sie einen sichtbaren aktiven **Falltyp** und anschließend dessen Feldbedingungen. Bei nur einem angebotenen Falltyp entfällt die Typauswahl. Es gelten dieselben Feldarten, UND-/ODER-Regeln, Bereiche und Leerwerte wie in der [Ereignisliste](#ereignisliste). Ein Fall ohne diesen Typ erfüllt keine Feldbedingung, auch nicht **Nein** oder **Nicht ausgefüllt**. Suche und Status wirken zusätzlich; ein Typwechsel entfernt die zugehörigen Feldbedingungen.

Im Block **Kontakt-Eintrag** können Sie einen Kontakttyp, dessen Feldbedingungen und einen Zeitraum wählen. Typ und Zeitraum funktionieren auch einzeln. **Ohne sichtbaren passenden Kontakt** zeigt Fälle, bei denen kein sichtbarer, lebender Kontakt alle Bedingungen erfüllt. Die Bedingungen des Falls gelten zusätzlich. Aktive Bedingungen erscheinen als entfernbare Chips.

**Protokoll:** Gültige Fall-Feldbedingungen oder ein verwendeter Kontakt-Block erzeugen einen Audit-Eintrag je normalisiertem Filterzustand in Ihrer Sitzung, mit Liste, Typ, Feld-Slugs und Trefferzahl, ohne Filterwerte oder Datensatz-IDs. Typwahl allein, verworfene Parameter, Seitenwechsel und die Wiederholung desselben Zustands erzeugen keinen neuen Eintrag. Der Suchbegriff gehört nicht zum Filterzustand; Tippen im Suchfeld erzeugt keinen Eintrag je Tastendruck. Kontakt-Feldfilter allein erzeugen diesen Eintrag nicht. Ausgegebene dynamische Personen-/Fallspalten haben ein separates Sammel-Audit. Die Bedingungen stehen in der teilbaren Adresse; persönliche Speicherung erfolgt ausschließlich über [Filter speichern](#2b-persönliche-listenansichten).

### Fall anlegen

1. Klicken Sie auf der Fallliste auf **Fall anlegen** (oder navigieren Sie zu `/cases/new/`).
2. Füllen Sie das Formular aus:
   - **Titel** (Pflichtfeld): Eine kurze Bezeichnung für den Fall (z. B. „Wohnungssuche", „Suchtberatung").
   - **Person:** Beginnen Sie mit der Eingabe des Pseudonyms – es erscheint eine Vorschlagsliste. Wählen Sie die passende Person aus. Ein Fall benötigt eine zugeordnete Person.
   - **Dokumentationstyp und Standardfeld:** Details stehen im konfigurierten Zusatzfeld; der mitgelieferte Typ verschlüsselt dieses Feld.
   - **Fallverantwortlich:** Wählen Sie die zuständige Person aus dem Dropdown (optional). Nur aktive Fachkräfte, Leitungen und Administratoren Ihrer Einrichtung stehen zur Auswahl. Verliert das gewählte Konto diese Berechtigung, bevor Sie speichern, meldet das Feld einen Fehler; Ihre übrigen Eingaben bleiben stehen.
3. Klicken Sie auf **Fall anlegen**.

Sie werden zur Detailseite des neuen Falls weitergeleitet.

> **Tipp:** Wenn Sie von der Detailseite der Person aus über **Fall anlegen** starten, ist die Person bereits vorausgefüllt.

### Fall-Detailseite

Die [Fallakte](screenshots/fallakte.webp) unter `/cases/<id>/` zeigt alle Bereiche untereinander. Auf dem Smartphone ist die Reihenfolge dieselbe wie am Computer.

- **Kopf** mit Titel, Status und Link zur Person. Bei einem offenen Fall ohne Sperre wählen Sie hier **Kontakt dokumentieren** oder **Bearbeiten**. Unter **Weitere Aktionen** (⋮) finden Sie je nach Berechtigung und Fallzustand die Schritte zum Schließen, Wiedereröffnen oder Löschen.
- **Stammdaten** mit der fallverantwortlichen Person, den Angaben zur Erstellung und bei geschlossenen Fällen dem Abschlussdatum. Darunter stehen die für Sie sichtbaren Zusatzfelder des Dokumentationstyps.
- **Zeitbudget**, wenn das Modul aktiv und ein Soll hinterlegt ist. Die Karte zeigt **Soll**, **Ist**, **Davon abrechenbar** und **Rest**. Bei weniger als 80 Prozent Verbrauch steht dort **Budget verfügbar**, ab 80 bis einschließlich 100 Prozent **Fast aufgebraucht** und darüber **Überschritten**. Ist für Ihre Rolle kein Feld für die Dauer verfügbar, sehen Sie das Soll und einen Hinweis.
- **Kontakte**, **Episoden** und **Wirkungsziele**. Mit dem Pfeil neben der Überschrift klappen Sie jeden Bereich einzeln auf und zu. Die Zusammenfassung bleibt sichtbar. Episoden und Ziele erscheinen nur bei eingeschaltetem Modul. **Alle Dateien dieses Falls** öffnet die gefilterte Dateiübersicht.

Die Kontaktzahlen und die erfassten Zeiten beruhen auf den Kontakten, die Sie sehen dürfen. Bei einem laufenden Löschantrag sehen Sie im Kopf **Löschung beantragt** und einen Hinweis. Wenn das Menü verfügbar ist, steht dort **Löschantrag läuft**.

### Konflikt beim Bearbeiten einer Episode

Hat sich eine Episode seit dem Öffnen ihres Bearbeitungsformulars geändert, wird das Speichern abgewiesen. Auch ein fehlender oder ungültiger Formularstand verhindert das Speichern. Ihre eingegebenen Texte und Datumswerte bleiben erhalten; der aktuelle Episodenstand steht darüber. Vergleichen Sie beide Stände und passen Sie Ihre Eingaben an, bevor Sie bewusst erneut **Speichern** wählen. Besonders bei einem inzwischen gesetzten Enddatum: Ein leeres Ende öffnet die Episode bei diesem erneuten Absenden wieder. Eine weitere zwischenzeitliche Änderung wird erneut abgewiesen (#2586).

### Fall bearbeiten

1. Öffnen Sie die Fall-Detailseite.
2. Klicken Sie auf **Bearbeiten**.
3. Ändern Sie Titel, Fallverantwortung, Dokumentationstyp oder dessen Zusatzfelder. Die zugeordnete Person bleibt fest. Wer als fallverantwortlich eingetragen ist, bleibt es auch nach einer Deaktivierung des Kontos oder nach dessen Wechsel in eine andere Einrichtung, bis Sie die Auswahl ändern; nach einem Wechsel steht dort „Nicht verfügbar“ statt des Namens.
4. Klicken Sie auf **Speichern**.

Bearbeiten lässt sich nur ein offener Fall ohne Aufbewahrungssperre. Wurde der Fall inzwischen geschlossen, öffnet sich das Formular nicht; beim Speichern erscheint der Hinweis „Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich.“ und Ihre Eingaben bleiben im Formular stehen.

### Fall schließen und wiedereröffnen

Leitung und Anwendungsbetreuung können einen Fall schließen und wiedereröffnen, sofern keine Aufbewahrungssperre besteht.

1. Öffnen Sie in der Fallakte **Weitere Aktionen** (⋮).
2. Wählen Sie **Schließen**. Der Fall erhält das aktuelle Abschlussdatum. Um später weiterzuarbeiten, wählen Sie im selben Menü **Wiedereröffnen**.

**Ein geschlossener Fall ist schreibgeschützt**, auch ohne Aufbewahrungssperre. Falldaten, Fallverantwortung, Budget, Episoden, Ziele, Meilensteine und Kontaktzuordnungen lassen sich erst nach dem Wiedereröffnen ändern. Die Akte zeigt den Stand der Ziele und Meilensteine als Text. Die Sammelaktion **Fallverantwortliche Fachkraft ändern** in der Fallliste weist geschlossene Fälle als nicht änderbar aus.

Die Kontakte selbst gehören zur Person. Soweit Ihre Rechte und die Sperren es zulassen, können Sie die Kontakte weiterhin bearbeiten, eine **Aufgabe erstellen** oder den Fall löschen beziehungsweise einen Löschantrag stellen. Aufgaben setzen das Aufgabenmodul voraus.

Bei einer Aufbewahrungssperre bleibt die Akte auch dann schreibgeschützt, wenn der Fall offen ist. Das Menü **Weitere Aktionen** entfällt. Wer die Sperre verwalten darf, findet **Verwalten** im Sperrhinweis. Ohne aktive Sperre steht **Legal Hold verwalten** für Berechtigte im Menü.

### Fall löschen

Ein versehentlich angelegter Fall lässt sich löschen. „Schließen" ist dafür **nicht** das richtige Mittel: Es ist eine fachliche Aussage über den Hilfeverlauf, und ein Fall, den es nie gab, hat keinen Verlauf.

1. Öffnen Sie die Fall-Detailseite.
2. Klicken Sie im Menü **Weitere Aktionen** (⋮) auf **Löschen**.
3. Die folgende Seite sagt Ihnen, welcher der beiden Wege gilt:
   - **Direkt in den Papierkorb** — bei Personen der Kontaktstufe „Nur Pseudonym".
   - **Löschantrag mit Bestätigung** — bei einer Person der Stufe „Mit Zusatzangaben". Geben Sie eine Begründung ein; die Seite nennt gleich, wer den Antrag bestätigen kann. Bestätigt wird er über **Datenschutz → Löschanträge**, wie bei Personen und Kontakten. Solange der Antrag läuft, bleibt der Fall unverändert nutzbar und ist als „Löschung beantragt" gekennzeichnet.
4. Bestätigen Sie.

Was dabei passiert:

- Der Fall verschwindet aus Fallliste, Statistik und Zeitstrom und liegt im **Papierkorb**. Episoden, Wirkungsziele und Dateianhänge gehen mit — sie kommen beim Wiederherstellen vollständig zurück.
- **Zugeordnete Kontakte bleiben bei der Person.** Sie werden nicht mitgelöscht und blockieren die Löschung auch nicht; sie verlieren ihre Fallzuordnung erst, wenn der Fall endgültig getilgt wird.
- Nach Ablauf der Papierkorb-Frist (Standard 30 Tage, dieselbe wie für gelöschte Personen) wird der Fall automatisch **anonymisiert**: Titel, typgebundene Zusatzfelder einschließlich Standardbeschreibung, Episoden, Wirkungsziele und Dateien sind dann unwiderruflich weg. Danach ist keine Wiederherstellung mehr möglich.
- In einer Datenauskunft nach Art. 15 DSGVO erscheint ein Fall im Papierkorb bis zu diesem Zeitpunkt in einem **eigenen Abschnitt** „Fälle im Papierkorb" — mit dem Hinweis, seit wann er gelöscht und ob er bereits endgültig anonymisiert ist.

> **Wiederherstellen** kann nur die **Anwendungsbetreuung** — über **Papierkorb** in der Kopfzeile der Fallliste. Dort steht auch **Jetzt endgültig anonymisieren**, wenn nicht auf die Frist gewartet werden soll.

> **Offline:** Ein gelöschter Fall verschwindet beim nächsten Abgleich auch aus den offline gespeicherten Daten auf Ihrem Gerät. Fälle lassen sich offline ohnehin nicht anlegen, bearbeiten oder löschen.

### Kontakte zuordnen und entfernen

Unter **Kontakte** sehen Sie die neuesten Einträge zuerst. Datum, Typ und Dauer führen zur Kontaktseite. Ist das Dauerfeld für Sie sichtbar, steht dort die Zahl der Minuten oder **ohne Dauer**. Das gilt auch bei ausgeschaltetem Zeitbudget. Vorhandene Zuordnungen stehen direkt am Kontakt.

Ändern können Sie die Zuordnung in einem offenen Fall ohne Aufbewahrungssperre, wenn Sie den Falltyp und den Kontakt sehen dürfen.

1. Gehört der Kontakt noch zu keinem Fall, wählen Sie ihn unter **Nicht zugeordneten Kontakt der Person hinzufügen** aus. Mit **Zuordnen** nehmen Sie ihn in die Fallakte auf.
2. Wählen Sie in der Kontaktzeile **Zuordnen**. Gibt es bereits eine Zuordnung, öffnen Sie **Aktionen für diesen Kontakt** (⋮) und wählen **Zuordnung ändern**.
3. Wählen Sie eine **Episode** und bei Bedarf ein **Wirkungsziel**. Hat der Kontakt noch keine Episode, schlägt die Akte eine zum Kontaktdatum passende Episode vor, sofern eine vorhanden ist. Prüfen Sie die Vorauswahl. Sie können auch **Keine Episode** oder **Kein Wirkungsziel** wählen.
4. Hat das Ziel Meilensteine, wählen Sie einen **Meilenstein** oder **Ohne Meilenstein**. Bei einem Zielwechsel wird die Meilensteinauswahl zurückgesetzt.
5. Mit **Speichern** übernehmen Sie die Auswahl gemeinsam. **Abbrechen** verwirft die Eingaben.

Sie sehen nur die Auswahl für die eingeschalteten Module. Sind Episoden und Wirkungsziele ausgeschaltet, entfällt das Zuordnen in der Zeile.

**Einzelne Verbindung lösen.** Wählen Sie im Kontaktmenü **Von der Episode lösen** oder **Vom Wirkungsziel lösen**. Beim Lösen vom Ziel entfällt auch der Meilenstein. Die jeweils andere Verbindung und die Zugehörigkeit zum Fall bleiben bestehen.

**Aus dem Fall entfernen** löst ohne Rückfrage die Verbindung zum Fall und damit auch zu Episode, Ziel und Meilenstein. Der Kontakt bleibt bei der Person und ist wieder zur Zuordnung verfügbar.

### Episoden

Mit Episoden gliedern Sie einen Fall in Phasen. Änderungen sind in einem offenen Fall ohne Aufbewahrungssperre möglich. Die zugeklappte Karte zeigt Titel, Zeitraum und Status. Wählen Sie den Titel, um die zugehörigen Kontakte und Aktionen einzublenden. Bei aktivem Zeitbudget zeigt die Karte die erfassten Minuten der zugeordneten Kontakte.

- **Neue Episode** öffnet das Formular. Geben Sie Titel und Beginn an. Ergänzen Sie bei Bedarf ein Ende sowie die Zusatzfelder des Dokumentationstyps. Beim mitgelieferten Typ ist das Standardfeld verschlüsselt. Wählen Sie **Episode erstellen**.
- **Bearbeiten** öffnet die Angaben zur Episode. Das Ende darf auf den Beginn fallen oder später liegen. Liegt es davor, bleiben Ihre Eingaben zur Korrektur stehen.
- **Abschließen** setzt das Ende auf heute. Liegt der Beginn in der Zukunft, korrigieren Sie über **Bearbeiten** den Beginn oder tragen Sie ein passendes Ende ein. Ohne Enddatum ist die Episode **aktiv**, mit Enddatum **abgeschlossen**.

Gibt es passende Kontakte im Fall, erscheint in der aufgeklappten Karte **+ Kontakt zuordnen**. Wählen Sie dort einen Kontakt aus. Bestätigen Sie mit **Zuordnen**. **Lösen** entfernt die Verbindung zur Episode. Möchten Sie zugleich ein Ziel oder einen Meilenstein wählen, nutzen Sie die [Kontaktzeile](#kontakte-zuordnen-und-entfernen).

### Wirkungsziele und Meilensteine

Ein Wirkungsziel beschreibt, was die Arbeit am Fall erreichen soll. Meilensteine halten einzelne Schritte fest. In einem offenen Fall ohne Aufbewahrungssperre können Sie die Einträge ändern. Für die Titel gelten jeweils höchstens **200 Zeichen**.

1. Wählen Sie **Neues Wirkungsziel**. Geben Sie den Titel ein und wählen Sie **Hinzufügen**.
2. Ist die Zielkarte zugeklappt, öffnen Sie sie über ihren Titel. Mit **Bearbeiten** ändern Sie Titel und Beschreibung. Bestätigen Sie mit **Speichern**.
3. Wählen Sie **+ Meilenstein**, geben Sie einen Titel ein und wählen Sie **Hinzufügen**.
4. Öffnen Sie den Meilenstein über seinen Titel. Wählen Sie **Bearbeiten** oder **Löschen**. Bestätigen Sie die Frage **Meilenstein wirklich löschen?** direkt in der Zeile mit **Löschen** oder wählen Sie **Abbrechen**.

Mit dem Haken neben dem Titel markieren Sie ein Ziel als erreicht oder einen Meilenstein als abgeschlossen. Drücken Sie erneut darauf, um die Markierung zurückzunehmen. Über den Titel können Sie die Karte ein- und ausklappen, ohne den Stand zu ändern.

**Kontakt zum Ziel hinzufügen.** Sind weitere Kontakte verfügbar, erscheint in der Zielkarte **+ Kontakt zuordnen**. Öffnen Sie die Auswahl und wählen Sie einen Kontakt und gegebenenfalls einen Meilenstein. Bestätigen Sie mit **Zuordnen**. Zum Ändern der Verbindung nutzen Sie das Menü in der [Kontaktzeile](#kontakte-zuordnen-und-entfernen).

**Zeitbudget an Ziel und Meilenstein.** Bei aktivem Zeitbudget können Sie beim Anlegen und Bearbeiten Stunden und Minuten eintragen. Das Soll kann zwischen einer Minute und 10.000 Stunden liegen. Die Karten zeigen Soll, Ist und Rest. Das Ist am Ziel umfasst die Kontakte des Ziels und seiner Meilensteine. Das Ist am Fall umfasst auch Kontakte ohne Ziel. Die Akte weist darauf hin, wenn die Teilbudgets zusammen den übergeordneten Plan übersteigen.

> **Beispiel:** Wirkungsziel „Stabile Wohnsituation" mit den Meilensteinen:
> - Erstberatung Wohnhilfe abgeschlossen
> - Antrag gestellt
> - Wohnung gefunden

### Berechtigungen im Fallmanagement

| Funktion | Assistenz | Fachkraft | Leitung | Anwendungsbetreuung |
|---|---|---|---|---|
| Fallliste einsehen | Nein | Ja | Ja | Ja |
| Fall anlegen und bearbeiten | Nein | Ja | Ja | Ja |
| Fall schließen / wiedereröffnen | Nein | Nein | Ja | Ja |
| Fall löschen bzw. Löschung beantragen | Nein | Ja | Ja | Ja |
| Fall-Papierkorb: wiederherstellen, endgültig anonymisieren | Nein | Nein | Nein | Ja |
| Kontakte zuordnen / entfernen | Nein | Ja | Ja | Ja |
| Episoden verwalten | Nein | Ja | Ja | Ja |
| Wirkungsziele und Meilensteine | Nein | Ja | Ja | Ja |

---

> **Weitere Fragen?** Die [FAQ](faq.md) beantwortet häufige Fragen zu Datenschutz, 2FA, Offline-Modus, Löschfristen und mehr.

---

## Aufbewahrung und Sperren

Leitung und Anwendungsbetreuung öffnen in Personen-, Fall- oder Ereignisakte
**Legal Hold verwalten**, tragen einen Grund und bei Bedarf ein Ablaufdatum
ein und setzen die Sperre. Dort lässt sie sich auch aufheben; beide Aktionen
werden protokolliert. Ein Personen-/Fall-Hold schützt auch zugehörige
Ereignisse und die Audit-Zeilen zu geschützten Zielen. Die Systemadministration
kann Holds in `/system/legal-holds/` aufheben.

**Legal Hold verwalten** erscheint nur, wenn die Einrichtung neue Holds für diese Art von Akte erlaubt (**Verwaltung → Einstellungen → Legal Holds**). Ist das ausgeschaltet, zeigt eine Akte den Einstieg nur, solange sie selbst unter einem aktiven Hold steht: Dort lässt sich der Hold einsehen und aufheben, ein neuer lässt sich nicht setzen. Dasselbe gilt unter **Datenschutz → Betroffenenrechte** und für **Hold setzen** an den Löschvorschlägen.

Solange ein Legal Hold aktiv ist, steht unter der Überschrift der Personen-, Fall-, Ereignis- oder Aufgabenseite **Aufbewahrungssperre (Legal Hold) · Schreibgeschützt**. Dieselbe Angabe tragen die Einträge in den Listen der Personen, Fälle, Kontakte, Aufgaben, Dateien und Aktivitäten, in beiden Papierkörben und unter **Datenschutz → Betroffenenrechte**, auch wenn die Sperre von einer verknüpften Akte stammt. Ebenso gekennzeichnet sind die Kontakte, Fälle und Aufgaben in der Personenakte, geschützte Dateien samt ihren Vorversionen in der Akte, die Einträge auf der Startseite, im Zeitstrom (auch Hausverbote) und in der Suche, die Listen der Lösch- und Berichtigungsanträge, gesperrte Personen bei der Zusammenführung und die Artikel unter **Legal Holds für Artikel**. Der Grund des Holds und die Akte, von der eine Sperre stammt, erscheinen dort nicht. Lesen und **Legal Hold verwalten** bleiben möglich. Bearbeiten, Löschen und Änderungen an zugehörigen Episoden, Zielen, Aufgaben, Zuordnungen und Dateien sind gesperrt; die entsprechenden Knöpfe fehlen, an geschützten Dateien auch **endgültig löschen**. Eine Datei ist auch geschützt, wenn eine ihrer Vorversionen nach einer aufgehobenen Zusammenführung zu einer anderen, gesperrten Person gehört; Akte, Dateiübersicht und Bestätigungsseite zeigen dann nur die Angabe, ohne die andere Person zu nennen. Ein geöffneter Zeitstrom übernimmt das Setzen oder Aufheben einer Sperre mit seiner nächsten Aktualisierung. In den Papierkörben fehlen bei gesperrten Einträgen **Wiederherstellen** und **Jetzt endgültig anonymisieren**; **Zusammenführung aufheben** fehlt, solange eine der beiden Personen gesperrt ist. Im Aufgaben-Eingang fehlen bei Aufgaben einer gesperrten Person die Statusknöpfe. Gesperrte Fälle und Aufgaben lassen sich für Sammelaktionen nicht auswählen; in der Vorschau einer Sammelaktion sind gesperrte Einträge mit „Für diesen Datensatz besteht eine aktive Aufbewahrungssperre.“ ausgenommen, soweit die Aktion abgelehnt würde. Löschanträge und Berichtigungsanträge lassen sich weiter stellen; genehmigt werden sie erst nach Aufhebung des Holds. Die Prüfseiten der Lösch-, Zusammenführungs-, Herabstufungs-, Berichtigungs- und Artikel-Löschanträge tragen dieselbe Angabe und bieten bis dahin nur **Ablehnen** an. Eine Zusammenführung lässt sich weder ausführen noch beantragen, solange eine der beiden Personen gesperrt ist. Öffnen Sie ein gesperrtes Formular über eine gespeicherte Adresse, kehren Sie zur Akte zurück, und dort steht „Für diesen Datensatz besteht eine aktive Aufbewahrungssperre.“ Neue Kontakte zu einer gesperrten Person können Sie weiter anlegen, **Kontakt dokumentieren** bleibt in der Personenakte. Ein gesperrter Fall nimmt keine neuen Kontakte auf. Neue Einträge zählen während eines Holds wie sonst als Fallaktivität. Offline erfasste Änderungen an Datensätzen, die inzwischen gesperrt sind, weist der Abgleich ab; sie bleiben unter **Nicht übertragene Änderungen** zur Prüfung erhalten.

Auch offline sehen Sie den zuletzt geladenen Sperrstatus. Ein neuer Kontakt ohne Fallbezug bleibt möglich. Eine direkte Sperre der Person verhindert auch das Anlegen neuer Aufgaben für diese Person. Sobald die letzte wirksame Sperre endet, aktualisieren Sie das Dossier online, damit die erlaubten Aktionen wieder erscheinen.

Der Nachtlauf schlägt abgelaufene Ereignisse „Mit Zusatzangaben“ vor; erst zwei verschiedene
berechtigte Personen mit **Löschbestätigung** geben sie manuell frei. Zurückstellen schützt bis
zum Datum; Ablehnen löscht nichts, frühestens nach der Wiedervorlagefrist
(Default 365 Tage) entsteht eine neue Vorlage. Auto-Freigabe bleibt Opt-in.

Den Vorschlag legt der Lauf an. Die manuelle Freigabe braucht zwei verschiedene aktive Personen der eigenen Einrichtung, jeweils mit Rolle Leitung oder Anwendungsbetreuung und dem Recht „Löschbestätigung“. Die erste Freigabe lässt den Vorschlag ausstehend (PENDING, „1 von 2 Freigaben“); erst die zweite andere Person gibt ihn endgültig frei (APPROVED). Mit nur einem berechtigten Konto bleibt es bei „1 von 2“; die erste Freigabe allein erlaubt keine Löschung. Zurückstellen, Legal Hold (auch aus der Personen-, Fall- oder Ereignisakte) und Ablehnung verwerfen die erste Freigabe mit Audit; bei einem erneuten manuellen Freigabeweg sind wieder zwei Freigaben nötig. Die Einrichtung benennt mindestens zwei berechtigte Konten. Die Compliance-Karte „Genehmiger für den Aufbewahrungslauf“ prüft Rolle und Anzahl (0 = kritisch, 1 = Warnung, mindestens 2 = ok). Die Karte „Genehmiger für Löschanträge“ zählt weiterhin aktive Löschantragsberechtigte unabhängig von ihrer Rolle. Ausnahme: Die Einrichtung kann die Auto-Freigabe nach mehrfacher Zurückstellung ausdrücklich einschalten (Opt-in, standardmäßig aus); nach der konfigurierten maximalen Zahl von Zurückstellungen und Ablauf der Wiedervorlage genehmigt der Lauf ohne zweite Person. Hold und Art. 18 schützen auch diesen Weg.
Ohne Fall beginnt die Stufenfrist beim Ereignisdatum, im offenen Fall bei
letzter fachlicher Fallaktivität (Fallback Anlage), geschlossen beim Abschluss.
Eine Typ-**Höchstfrist (verkürzt nur)** ersetzt den Freigabeschritt nicht.

Auch die Herabstufung „Mit Zusatzangaben“ → „Nur Pseudonym“ benötigt bei
vorhandenen Ereignissen einen Antrag und eine andere Person mit diesem Recht.
Ohne Ereignis gilt die Inaktivitätsfrist `retention_identified_days` nur für „Nur Pseudonym“ ohne offene Fälle. Der Anker ist der jüngste Zeitpunkt aus Personenänderung (`updated_at`), fachlicher Fallaktivität (`last_activity_at`), Aufgabenänderung und Anhangsänderung an Person oder Fall (Anlage, Ersetzung oder Entfernung). Personen „Mit Zusatzangaben“ ohne Ereignis sind von der automatischen Anonymisierung ausgenommen; der Vorschlagsweg unterstützt bisher nur Ereignisse, für diese Personen fehlt eine automatische Fristvollstreckung. Personen „Nur Pseudonym“ ohne Ereignis mit offenem Fall sind vom Inaktivitätszweig ausgenommen. Die Einrichtung prüft ereignislose Personen „Mit Zusatzangaben“ regelmäßig und stellt bei Bedarf einen Löschantrag; das Prüfintervall hält sie im Löschkonzept fest. Maßgeblich ist [`anonymization.py`](../src/core/retention/anonymization.py). Hold und Art. 18 stellen Löschung, Anonymisierung und
Historien-Redaktion zurück. Nach Anonymisierung zeigt der
Papierkorb noch offene Historienfassungen an; regulär redigiert sie der Nachtlauf.
Abgeschlossene Lösch-, Zusammenführungs- und Herabstufungsanträge bleiben
1095 Tage (konfigurierbar) erhalten. Die Monatszählwerte bleiben auch nach
manueller Ereignislöschung unbefristet erhalten.

*Anlaufstelle – Dokumentationssystem für niedrigschwellige soziale Hilfsangebote*

## Freitext-Review

Über **Datenschutz → Freitext-Review** öffnen Sie `/free-text-review/`. Die Liste zeigt ausschließlich sichtbare, nicht leere, unverschlüsselte Ereignis-Freitexte der aktuellen Einrichtung. Leitung und Anwendungsbetreuung können diese im Rahmen der bestehenden Leserechte prüfen; Assistenz und Fachkraft haben keinen Zugriff. Typ- und Feldschutz gelten zusätzlich; verschlüsselte oder nicht als Text/Textarea konfigurierte Werte fehlen. Ereignisse von Personen im Papierkorb oder inaktiven Personen bleiben verborgen; Ereignisse ohne Person können sichtbar bleiben. Systemadministration erhält keinen Zugang.

Als Modell steht nur **Ereignis-Freitexte** zur Verfügung. Filtern Sie bei Bedarf nach **Geändert bis**, **Erfasst oder geprüft von** und einem **Musterhinweis**. Die Einrichtung kommt aus der angemeldeten Sitzung. Mit **Text prüfen** öffnen Sie den einzelnen Text und können ihn bis einschließlich des gewählten Tages markieren oder die Markierung zurücknehmen. Geänderter Inhalt oder eine abgelaufene Frist benötigt eine erneute Prüfung. Das Markieren und Zurücknehmen wird ohne Textinhalt auditiert; der Ursprungstext wird dabei nicht geändert. **Ursprungstext öffnen** führt zur Ereignis-Detailseite.

Die früheren festen Personen-Notizen und Fall-, Episoden- und Aufgabenbeschreibungen sind keine Review-Ziele mehr. Die dynamischen Standardfelder dieser Träger sind in der mitgelieferten Konfiguration verschlüsselt und nicht Teil der Liste; auch unverschlüsselt konfigurierte dynamische Felder dieser Träger werden hier nicht geprüft. Titel und Pseudonyme bleiben Klartext-Navigationsanker außerhalb der Prüfliste.

Telefon-, E-Mail-, Datums- und Adressmuster werden ausschließlich lokal auf dem Server heuristisch erkannt. Die Hinweise können falsch sein und sensible Angaben übersehen; sie sind keine DSGVO-Garantie. Der erste Vorschlag öffnet nur die Kontakterfassung ohne Vorbefüllung. Verwenden Sie bei einer eigenen Neuerfassung ein tatsächlich verschlüsseltes Feld. Die weiteren Hinweise empfehlen, die Sensibilität organisatorisch zu prüfen oder den Ursprungstext manuell zu neutralisieren. Keiner der Hinweise kopiert, entschlüsselt oder verändert Inhalte oder Sensibilität automatisch. Der Review ist nur online verfügbar.
