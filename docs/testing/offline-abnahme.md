# Online- und Offline-Arbeitswege prüfen

Prüfbogen für #2989 zur gemeinsamen Abnahme #2981. Alle Wege auf demselben Commit mit synthetischen Testdaten prüfen. Eine leere Ergebniszelle bedeutet **offen**.

| Angaben je Durchlauf | Eintrag |
|---|---|
| Vollständige Commit-ID, Datum und Zeitraum in UTC | ___ |
| Umgebung, sichtbare Version, Testdaten, prüfende Person | ___ |
| Betriebssystem, Browser mit Version, Abmessungen, Sprache, Zeitzone | ___ |
| Protokolle und Bildschirmfotos vor und nach dem Wechsel | ___ |

Für jede Variante die zugehörige Zeile kopieren. Die Platzhalter unter SHA, Datum und Ergebnis mit der vollständigen Commit-ID, dem Tag in UTC, dem Ergebnis und einem Beleglink ersetzen. **B** bedeutet bestanden, **F** fehlgeschlagen und **N** nicht geprüft. Bei F und N Befund oder Grund ergänzen. Erwartete Abweichungen und übersprungene Tests gesondert ausweisen. Bildschirmfotos und Protokolle bleiben außerhalb des Repositorys. Keine Anmeldedaten abbilden.

## Anforderungen und Prüfwege

Die erste Ziffer entspricht der Abnahmebedingung in #2989. Die folgenden Tabellen ordnen die automatischen Prüfungen T01 bis T34 und die [Geräteschritte](#geräteprotokoll) G1 bis G14 zu. Ein Browserfall kann einzelne Beobachtungen eines Gerätewegs belegen. Für die installierte App braucht es das Geräteprotokoll.

| Nr. | Anforderung | Automatisch | Gerät oder Abschluss |
|---|---|---|---|
| 1.1 | Navigation gleich (Links, Icons, Labels) bei 1280 und 390 | T01, T31 | G2 |
| 1.2 | Aktive Markierung je Seite | T01, T31 | G2 |
| 1.3 | Suchposition | T01 | G2 |
| 1.4 | Hauptaktionen und „Neu erstellen“ (Kontakt, Aufgabe) | T01, T04, T31 | G2 |
| 1.5 | Tabulatorfolge der Kopfzeile und Navigation | T02 | G2 |
| 1.6 | Fokus sichtbar und nachvollziehbar | T02 | G2 |
| 1.7 | Touch (≥ 44 px, keine Überdeckung) | T03, T21, T22 | G2 |
| 1.8 | „Schnell verlassen“ online und offline | T03, T23 | G8 |
| 1.9 | Dieselbe mitgenommene Person durch alle Schritte | T04, T32 | G2 |
| 1.10 | Suche, Filter, Rückweg offline | T05 | G2 |
| 1.11 | Fehlende lokale Daten | T05, T06 | G2 |
| 2.1 | Geöffnetes Formular behält Eingaben bei **Netzverlust** | T07, ergänzend T18 und T19 zum Abbrechen | G3 |
| 2.2 | Serverausfall bei bestehendem Netz | T08 belegt Hinweis, gespeicherten Wert und einmalige Übertragung einer Aufgabe | G4 prüft den offenen Formularzustand und Fokus separat |
| 2.3 | Fokus bleibt bei Netzverlust und Wiederverbindung | T07 | G3 |
| 2.4 | Offline-Kaltstart nutzt den Precache | T09, T28 | G3 |
| 2.5 | Kontakt **und** Aufgabe nach Wiederverbindung genau einmal | T07, T08, T29 | G3, G6 |
| 2.6 | Gerätezeitzonen | T10, T20 | G9 |
| 2.7 | Tageswechsel | T10, T20 | G9 |
| 2.8 | Zeitumstellung | T10, T11 | G9 |
| 3.1 | Alte Cache-Generation wird ersetzt, ungesendete Queue bleibt | T12, T29 | G5 |
| 3.2 | Alte IndexedDB-Inhalte | T29, T33, T34 | G5 |
| 3.3 | PWA startet nach dem Update ohne Netz | T29 | G5 |
| 3.4 | Alter Offline-Kontakt bleibt bearbeitbar | T29 | G5 |
| 3.5 | Update unterbricht keine laufende Erfassung | T30 | G5 |
| 4.1 | Installierte PWA iOS und Android, frisch und Update | – | G1, G5 |
| 4.2 | Zwei Tabs | T13 | G6 |
| 4.3 | Serverausfall bei Netz | T08 | G4 |
| 4.4 | Offline-Neustart | T09 | G3 |
| 4.5 | Schlüsselablauf (Leerlauf, absolut) | T27 | G7 |
| 4.6 | Wiederanmeldung mit ungesendeter Arbeit | T14 | G7 |
| 4.7 | Widerruf | T15 | G7, G11–G13 |
| 4.8 | Rechte Fachkraft/Assistenz | T01, T04, T16, T32 | G8, G12 |
| 4.9 | Shell-Neutralität | T24, T25, T26 | G8 |
| 4.10 | DE/EN | T01, T04 | G8 |
| 4.11 | Lesbarkeit bei heller und dunkler Systemeinstellung | T17 | G8 |
| 5.1 | Commit-SHA, Umgebung, Rolle, Gerät/Browser, Ergebnis, Screenshots | – | Nachweisordner und Erfassungsbogen |
| 5.2 | CI/E2E projektüblich | – | Protokolle des gemeinsamen Prüflaufs |
| 5.3 | Doku DE/EN | – | Dokumentation und Übersetzungsstand |
| 5.4 | Meilenstein-Checkpoint | – | Meilensteinprotokoll und Freigabe |

## Automatische Prüfungen

Bei „System“ die tatsächliche Gerätezeitzone des Testlaufs, bei „Browserstandard“ die verwendete Fensterbreite notieren. Bei mehreren Rollen, Sprachen, Auflösungen oder Engines erhält jede ausgeführte Variante ein eigenes Ergebnis. Die Prüfungen mit Vitest verwenden eine Browsernachbildung. Für den WebKit-Kurzlauf die Online-Fälle T31 und T32 und die weiteren Fälle des Markers `offline_smoke` getrennt vom tatsächlichen iOS-Lauf ausweisen.

| Prüfung | Datei und Test | Technik | Breite in px | Rolle | Sprache | Zeitzone | SHA | Datum | Ergebnis und Beleg |
|---|---|---|---|---|---|---|---|---|---|
| T01 · Navigation | `src/tests/e2e/test_offline_parity_chrome.py::test_chrome_matches_online_and_cold_offline` | Chromium | 1280, 390 | Fachkraft und Assistenz | DE, EN | System | ___ | ___ | ___ |
| T02 · Tabulator | `src/tests/e2e/test_offline_parity_chrome.py::test_full_tab_order_matches_online_and_offline` | Chromium | 1280, 390 | Fachkraft und Assistenz | DE | System | ___ | ___ | ___ |
| T03 · Ausstieg | `src/tests/e2e/test_offline_parity_chrome.py::test_quick_exit_leaves_from_cold_offline_on_a_phone` | Chromium | 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T04 · Dossier | `src/tests/e2e/test_offline_parity_dossier.py::test_same_person_online_and_offline_dossier` | Chromium | 1280, 390 | Fachkraft und Assistenz | DE, EN nur Assistenz bei 390 | System | ___ | ___ | ___ |
| T05 · Filter | `src/tests/e2e/test_offline_parity_dossier.py::test_list_dossier_return_keeps_filters_online_and_offline` | Chromium | 1280, 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T06 · Fehlende Person | `src/tests/e2e/test_offline_android_journeys.py::TestColdStartShellAssets::test_cold_offline_client_shell_renders_graceful_notice` | Chromium | 412 | Ohne Anmeldung | DE | System | ___ | ___ | ___ |
| T07 · Eingaben | `src/tests/e2e/test_offline_android_journeys.py::TestMidSessionCaptureRoundtrip::test_open_contact_and_task_keep_values_and_focus_across_loss_and_return` | Chromium | 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T08 · Serverausfall | `src/tests/e2e/test_offline_android_journeys.py::TestMidSessionCaptureRoundtrip::test_timed_out_native_post_shows_notice_on_server_page_and_syncs_once` | Chromium | 1280, 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T09 · Kaltstart | `src/tests/e2e/test_offline_android_journeys.py::TestColdStartShellAssets::test_cold_offline_shell_loads_sync_orchestrator` | Chromium | 412 | Ohne Anmeldung | DE | System | ___ | ___ | ___ |
| T10 · Zeitzonen | `src/tests/e2e/test_offline_parity_time.py::test_same_contact_shows_the_same_time_online_and_offline` | Chromium | 390 | Fachkraft | DE | UTC, America/Los_Angeles, Pacific/Auckland | ___ | ___ | ___ |
| T11 · Doppelte Stunde | `src/tests/e2e/test_offline_dst_fold.py::TestOfflineDoubleHour::test_ambiguous_hour_requires_a_choice_and_stores_either_fold` | Chromium | Browserstandard | Anwendungsbetreuung | DE | System | ___ | ___ | ___ |
| T12 · Generation | `src/tests/e2e/test_sw_update_keeps_unsent_queue.py::test_update_drops_old_generation_and_keeps_unsent_queue` | Chromium | Browserstandard | Fachkraft | DE | Europe/Berlin | ___ | ___ | ___ |
| T13 · Zwei Tabs | `src/tests/e2e/test_sw_robustness.py::test_queue_ack_handshake_survives_multiple_open_tabs` | Chromium | Browserstandard | Anwendungsbetreuung | DE | System | ___ | ___ | ___ |
| T14 · Wiederanmeldung | `src/tests/e2e/test_offline_form_relogin_replay.py::TestOfflineFormRequestAfterNewSignIn::test_queued_form_is_saved_once_with_the_current_token` | Chromium | Browserstandard | Fachkraft | DE | Europe/Berlin | ___ | ___ | ___ |
| T15 · Widerruf | `src/tests/e2e/test_offline_revocation_journey.py::TestRevocationOnSync::test_anonymized_person_is_purged_from_indexeddb_on_next_sync` | Chromium | Browserstandard | Fachkraft | DE | System | ___ | ___ | ___ |
| T16 · Modulgrenze | `src/tests/e2e/test_offline_create_shell_journeys.py::TestOfflineWorkItemShellAssistantGate::test_assistant_sees_gate_not_form` | Chromium | 412 | Assistenz | DE | System | ___ | ___ | ___ |
| T17 · Darstellung | `src/tests/e2e/test_offline_parity_chrome.py::test_dark_system_setting_keeps_shell_readable` | Chromium | 1280, 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T18 · Abbrechen | `src/tests/e2e/test_offline_parity_forms.py::test_cancel_returns_to_the_expected_work_path` | Chromium | 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T19 · Abbruch im Dossier | `src/tests/e2e/test_offline_parity_forms.py::test_cancel_closes_offline_dossier_forms_and_keeps_the_person` | Chromium | 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T20 · Normalzeit | `src/tests/e2e/test_offline_dst_fold.py::test_offline_contact_uses_application_timezone` | Chromium | Browserstandard | Anwendungsbetreuung | DE | UTC, America/Los_Angeles | ___ | ___ | ___ |
| T21 · Schutzfläche 1 | `src/tests/e2e/test_quick_exit_geometry.py::TestQuickExitGeometry::test_button_covers_no_control_on_online_pages` | Chromium | 390 bis 1440 | Anwendungsbetreuung | DE | System | ___ | ___ | ___ |
| T22 · Schutzfläche 2 | `src/tests/e2e/test_quick_exit_geometry.py::TestQuickExitGeometry::test_button_covers_no_control_in_the_offline_pages` | Chromium | 390 bis 1440 | Ohne Anmeldung | DE | System | ___ | ___ | ___ |
| T23 · Ausstieg online | `src/tests/e2e/test_quick_exit.py::TestSchnellVerlassen::test_knopf_navigiert_zur_zielseite_und_beendet_die_sitzung` | Chromium | Browserstandard | Fachkraft | DE | System | ___ | ___ | ___ |
| T24 · Neutrale Hülle | `src/tests/offline/test_offline_shell_neutrality.py::TestShellNeutrality::test_body_is_byte_identical_anonymous_vs_authenticated` | Django | – | Leitung und Gast | DE | – | ___ | ___ | ___ |
| T25 · Neutrale Hülle | `src/tests/offline/test_offline_shell_neutrality.py::TestShellNeutrality::test_carries_no_user_identity` | Django | – | Leitung | DE | – | ___ | ___ | ___ |
| T26 · Neutrale Hülle | `src/tests/offline/test_offline_shell_neutrality.py::TestShellNeutrality::test_carries_no_session_bound_attributes` | Django | – | Leitung | DE | – | ___ | ___ | ___ |
| T27 · Schlüsselfrist | `tests/js/offline-key-max-age.test.mjs::absolute key lifetime` | Vitest | – | – | – | simulierte Uhr | ___ | ___ | ___ |
| T28 · Vorladen | `src/tests/e2e/test_sw_robustness.py::test_precache_includes_offline_sync_core_assets` | Chromium | Browserstandard | Ohne Anmeldung | DE | System | ___ | ___ | ___ |
| T29 · Altbestand | `src/tests/e2e/test_sw_update_keeps_unsent_queue.py::test_update_with_legacy_indexeddb_keeps_old_entries_editable_and_sends_once` | Chromium | 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T30 · Offene Erfassung | `src/tests/e2e/test_sw_update_keeps_unsent_queue.py::test_update_during_offline_capture_does_not_reload` | Chromium | 390 | Fachkraft | DE | System | ___ | ___ | ___ |
| T31 · Navigation online | `src/tests/e2e/test_offline_parity_chrome.py::test_online_phone_navigation_and_create_menu` | Chromium, WebKit | 390 | Fachkraft | DE | Europe/Berlin | ___ | ___ | ___ |
| T32 · Dossier online | `src/tests/e2e/test_offline_parity_dossier.py::test_online_phone_dossier_for_assistant` | Chromium, WebKit | 390 | Assistenz | DE | Europe/Berlin | ___ | ___ | ___ |
| T33 · Datenbank | `tests/js/offline-legacy-queue.test.mjs::upgrades Dexie v4 and preserves queued work and the encrypted event` | Vitest | – | – | – | – | ___ | ___ | ___ |
| T34 · Warteschlange | `tests/js/offline-legacy-queue.test.mjs::replays a v0.99.13 queue row once with its original payload and key` | Vitest | – | – | – | – | ___ | ___ | ___ |

### Was die einzelnen Prüfungen belegen sollen

| Prüfung | Beobachtung |
|---|---|
| T01 | Rahmen und Suchposition bei Kaltstart mit derselben Person vergleichen. |
| T02 | Reihenfolge und sichtbare Haltepunkte prüfen. |
| T03 | Touch nach Kaltstart. Den Online-Ausstieg separat belegen. |
| T04 | Felder, Kopf, Chronik, Aufgaben und Rollengrenze im selben Dossier. |
| T05 | Rückweg zur sortierten, gefilterten Liste auch bei nicht vorbereiteter Person. |
| T06 | Aufruf einer unbekannten ID mit vorbereitetem Worker. |
| T07 | Kontakt und Aufgabe getrennt. Fokus und Werte erhalten. Je Testkennung genau einen Servereintrag nachweisen. |
| T08 | Zeitüberschreitung beim Senden einer Aufgabe. Hinweis und einmalige Übertragung. Offener Formularzustand separat in G4. |
| T09 | Der Synchronisationsdienst ist in der kalt gestarteten Hülle verfügbar. |
| T10 | Dieselben Kontakte mit lokalen und serverseitigen Zeitwerten vergleichen. |
| T11 | Beide Auswahlwerte und die in der Datenbank gespeicherten UTC-Zeitpunkte belegen. |
| T12 | Älterer Cache-Name und mit dem aktuellen Formular gespeicherte Aufgabe. |
| T13 | Eine Bestätigung aus zwei Tabs. Den Datensatz auf dem Server unter G6 nachprüfen. |
| T14 | Gespeicherte Eingabe nach neuer Anmeldung mit aktuellem Formularschutz einmalig übertragen. |
| T15 | Anonymisierte Person nach der nächsten Synchronisation lokal entfernt. |
| T16 | Das Aufgabenformular bleibt für die Assistenz verborgen. Ein Hinweis ist sichtbar. |
| T17 | Dunkle Systemeinstellung. Das helle Erscheinungsbild bleibt lesbar. |
| T18 | Rückweg aus Kontakt- und Aufgabenformular. |
| T19 | Dossierformular schließen und bei derselben Person bleiben. |
| T20 | Anzeige über die Tagesgrenze hinweg. |
| T21 | Überdeckung online. |
| T22 | Geometrie der per HTTP geöffneten Hülle bei deaktiviertem Service Worker. |
| T23 | Navigation zum simulierten Ziel und Ende der Sitzung. |
| T24 | Identischer Seiteninhalt für Gast und angemeldete Person. |
| T25 | Keine Identitätsmerkmale. |
| T26 | Keine Sitzungsattribute. |
| T27 | Leerlauf und absolute Frist getrennt. |
| T28 | Zentrale Skripte für den ersten Offline-Start. |
| T29 | Veraltetes Paket verwerfen. Vorbereitete Person öffnen, alten Kontakt bearbeiten, mit Aufgabe genau einmal übertragen. |
| T30 | Beim Update bleiben Dokument, Wert und Fokus erhalten. Hinweis zum Neuladen ist sichtbar. |
| T31 | Navigation, aktive Seite und Einstieg zur Erfassung. |
| T32 | Felder und Aufgabe sichtbar, Falltitel verborgen. |
| T33 | Keine Klartextzeit mehr im Index oder im Kontakt. Verschlüsselte Inhalte und Warteschlangeneintrag bleiben erhalten. |
| T34 | Anfrage im alten Format mit ursprünglichem Schlüssel genau einmal senden. |

T18 und T19 prüfen ergänzend das bewusste Abbrechen. Den Erhalt von Eingaben bei Netzverlust prüft T07. Bei T08 kann der Hinweis auf die ausstehende Übertragung das Formular ersetzen. Diesen Fall unter G4 ausdrücklich festhalten.

T29 kombiniert eine vorbereitete ältere Cache-Generation mit einem echten Wechsel des Service Workers im Browser. Die Datenbank der Versionen 0.99.12 und 0.99.13 hatte bereits Dexie-Schema 5. T33 prüft zusätzlich den älteren Übergang von Schema 4 auf 5. Diese Versionen der Browserdatenbank sind von den Versionen der verschlüsselten Personenpakete zu unterscheiden. Ein Wechsel zwischen zwei tatsächlich ausgelieferten App-Versionen gehört zu G5.

## Geräteprotokoll

Lege für **jedes** der folgenden vier Profile eine Kopie an. Alle Felder sind zunächst offen.

| Plattform | Frische Installation | Benutztes Profil mit offenen Änderungen |
|---|---|---|
| iPhone oder iPad, Safari | Teilen → Zum Home-Bildschirm | Vorhandene App über die Kachel öffnen |
| Android, Chrome | Menü → App installieren oder Zum Startbildschirm hinzufügen | Vorhandene App über die Kachel öffnen |

Verwende ausschließlich synthetische Daten auf der vereinbarten HTTPS-Testumgebung. Bereite je Profil ein eigenes Konto als Fachkraft und ein zweites als Assistenz vor. Für Rollenänderungen und Widerruf braucht die prüfende Person ein separates Administrationsprofil. Die Gerätesperre und Geräteverschlüsselung müssen aktiv sein. Die Einrichtung legt Leerlaufzeit und absolute Schlüsselfrist fest. Notiere beide vor Beginn. Beachte auch die [Geräte-Prüfmatrix](manual-test-matrix.md) und das Mobilprofil.

**Vor dem Update** die Person auf dem bisherigen Stand mitnehmen, einen Kontakt und eine Aufgabe ohne Netz speichern und einen weiteren Kontakt als angefangene Eingabe offen lassen. Die Versionsänderung mit dem Betrieb der Testumgebung abstimmen. Beginne beim Bestandsprofil mit G5. Kein Löschen der App oder der Website-Daten zwischen den beiden Ständen.

| Protokollfeld | Angabe |
|---|---|
| Datum und Uhrzeit in UTC, prüfende Person, Testumgebung | ___ |
| Vollständige Commit-ID, sichtbare Version, bei Update auch Ausgangsstand und beide Cache-Namen | ___ |
| Gerät, System- und Browserversion, Installationsart, Profil | ___ |
| Rolle, Sprache, Bildschirmbreite, hell oder dunkel, Gerätezeitzone | ___ |
| Leerlauffrist, absolute Frist, Art der Netzunterbrechung | ___ |
| Belegordner mit Bildschirmfotos und Befunden | ___ |

Halte pro Schritt Datum, Ergebnis, tatsächliches Verhalten und Beleg fest. Bei einer Synchronisation gehören die Kennungen der Testdaten, die Zuordnung zu Person und Fall sowie die Zählerstände vor und nach der Verbindung dazu. Bei einem Fehler den Schritt im zweiten Profil separat prüfen. Für Änderungen an Rollen, Passwort und Testdaten jeweils eigene Testkonten oder vorbereitete Testfälle verwenden.

| Nr. | Ausführung und erwartetes Verhalten | Datum · Ergebnis · Beobachtung und Beleg |
|---|---|---|
| G1 | Frisch installieren und über das Symbol starten. Die App öffnet sich im eigenen Fenster. Systemleiste und Bildschirmränder verdecken keine Bedienelemente. Als Fachkraft online das Passwort eintippen. Eine Person mit „Offline mitnehmen“ speichern. „Lokal verfügbar“ erscheint nach dem Download. | ___ |
| G2 | Online den Zeitstrom, Aufgaben und Personen öffnen. In der Personenliste suchen, die mobilen Filter kombinieren, anwenden und schließen. Die mitgenommene Person öffnen und zur gefilterten Liste zurückkehren. Offline mit derselben Person wiederholen. Auswahl, aktive Markierung, Reihenfolge beim Tabben, Fokus und Touch-Ziele vergleichen. Tastatur und Suchfeld verdecken keine Hauptaktion. Eine nicht mitgenommene Person über ihren Link öffnen. Ein Hinweis erklärt die fehlenden Daten. | ___ |
| G3 | Im Flugmodus für die mitgenommene Person einen Kontakt und eine Aufgabe speichern. Die App ganz schließen und über das Symbol starten. Die lokale Chronik öffnet sich. Auch die gespeicherte Detailadresse prüfen. Eine ungültige Aufgabe korrigieren. Nach Netzrückkehr die Daten im zweiten Profil prüfen. Nach einem weiteren Verbindungswechsel gibt es jeden Eintrag genau einmal mit der richtigen Zuordnung. | ___ |
| G4 | Kontaktformular öffnen, eingeben und den Cursor im Feld belassen. In einem vorbereiteten Testnetz nur den Testserver unerreichbar machen, während das Gerät verbunden bleibt. Werte und Fokus vor und nach Rückkehr des Servers vergleichen. Den gleichen Ablauf mit Speichern wiederholen. Falls eine Hinweisseite erscheint, Inhalt und Fokusverlust getrennt notieren. Die Bestätigung einer zwischengespeicherten Anfrage allein belegt keinen Formularerhalt. Auf dem Server darf kein doppelter Eintrag entstehen. | ___ |
| G5 | Im benutzten Profil die Verbindung erst nach Bereitstellung des neuen Standes herstellen. Beim Update bleiben die offenen Eingaben stehen und der Hinweis zum Neuladen erscheint. Den Entwurf abschließen, danach im Flugmodus erneut starten. Ausstehende lokale Arbeit lässt sich öffnen und ändern oder wie vorgesehen übertragen. Für ein unbrauchbares Personenpaket erscheint ein Hinweis. Nach Wiederverbindung jeden Eintrag und den letzten Bearbeitungsstand auf dem Server genau einmal nachweisen. Bereits beim ersten Verbinden übertragene Arbeit gesondert notieren. | ___ |
| G6 | Dieselbe Sitzung in zwei Fenstern oder Tabs öffnen und offline eine Aufgabe anlegen. Beide Ansichten wieder verbinden. Nur eine Aufgabe entsteht. Falls die installierte App und der Browser verschiedene Speicher verwenden, diesen Unterschied und die damit ungeprüfte Kombination festhalten. | ___ |
| G7 | Mit ausstehendem Eintrag die App zuerst bis zur Leerlauffrist ruhen lassen. In einem zweiten Durchgang bis zur absoluten Frist aktiv halten. Nach Fristablauf ist die lokale Ansicht gesperrt. Online mit demselben Passwort neu anmelden. Erlaubte ausstehende Arbeit bleibt erhalten. Bei einer nicht erreichbaren Widerrufsprüfung darf keine Übertragung erfolgen. | ___ |
| G8 | Die Wege aus G2 getrennt als Fachkraft und Assistenz auf Deutsch und Englisch bei heller und dunkler Systemeinstellung prüfen. Nur die jeweils erlaubten Angaben und Aktionen erscheinen. Die neutrale Seitenhülle zeigt keine fremde Identität. Texte und Schaltflächen bleiben lesbar. „Schnell verlassen“ jeweils mit einem eigenen Testprofil online, nach Offline-Neustart und nach Wiederverbindung auslösen. Die Anwendung wird verlassen und der Inhalt ist verdeckt. | ___ |
| G9 | Einen Testkontakt nahe dem Tageswechsel speichern. Mit einer anderen Gerätezeitzone die Zeit im Dossier und im Zeitstrom online und offline prüfen. Datum und Uhrzeit folgen der Einrichtungszeitzone. Reine Datumsfelder bleiben am selben Tag. Den automatisierten Beleg für die doppelte Stunde verknüpfen. | ___ |
| G10 | Den ersten Download einer weiteren Testperson bei langsamer Verbindung starten. Die Bereitschaftsanzeige darf erst erscheinen, wenn die Daten vorliegen. Registrierung des Service Workers und Speicherstatus prüfen. | ___ |
| G11 | Nach vollständiger Übertragung abmelden und ohne Netz öffnen. Die bisherigen Personendaten dürfen nicht mehr zugänglich sein. Mit einem eigenen Testkonto den Passwortwechsel prüfen. Die Daten nach Anmeldung mit dem neuen Passwort erneut vorbereiten. | ___ |
| G12 | Im zweiten Profil die Rolle der Fachkraft auf Assistenz ändern. Das erste Gerät verbinden und die Person erneut öffnen. Die sichtbaren Angaben entsprechen den verbleibenden Rechten. Zuvor geschützte Felder bleiben verborgen. | ___ |
| G13 | Zwei Testkontakte zur Offline-Bearbeitung vorbereiten. Im zweiten Profil den ersten Kontakt löschen. Für den zweiten einen bereits vorbereiteten Testfall zur Anonymisierung verwenden. Alte Einträge offline ändern und wieder verbinden. Weder gelöschte noch anonymisierte Angaben dürfen zurückkehren. Den Hinweis und den Verbleib der lokalen Änderungen festhalten. | ___ |
| G14 | In einem Offline-Formular mit Dateifeld den Hinweis zum späteren Nachreichen prüfen. In einem online geöffneten Formular eine Testdatei auswählen und vor dem Speichern die Verbindung trennen. Die Datei bleibt außerhalb der Warteschlange. Nach der Wiederverbindung online speichern und den Anhang einmal prüfen. | ___ |

Für #3087 die mobilen Filter, den Kaltstart, das Bearbeiten und die anschließende Übertragung auf einem **physischen iOS-Gerät** ausdrücklich dokumentieren. Eine Beobachtung auf Android und ein WebKit-Lauf am Rechner lassen diese Zeile offen.

G12 und G13 ergänzen die Fälle ENT-OFFL-14, ENT-OFFL-16 und ENT-OFFL-17. Der historische Fall ENT-OFFL-18 setzt eine lokale Warteschlange für Dateianhänge voraus. Solange Anhänge nur online gespeichert werden können, diese Voraussetzung als fehlend dokumentieren und den tatsächlich prüfbaren Weg G14 gesondert bewerten.

## Abschluss am gemeinsamen Stand

| Nr. | Prüfung | SHA | Datum | Ergebnis und Beleg |
|---|---|---|---|---|
| 5.1 | Testumgebung, ausgeführte Varianten und Belege einschließlich der Bilder vor und nach dem Wechsel abgleichen. | ___ | ___ | ___ |
| 5.2 | Python, JavaScript, Chromium, WebKit und Export anhand der Abschlussprotokolle prüfen. | ___ | ___ | ___ |
| 5.3 | [Handbuch auf Deutsch](../user-guide.md), [englische Fassung](../en/user-guide.md) und Übersetzungsstand abgleichen. | ___ | ___ | ___ |
| 5.4 | Kurzprotokoll und Release-Checkliste abgleichen. Offene Gerätefälle und Befunde im Teststatus verlinken. | ___ | ___ | ___ |
