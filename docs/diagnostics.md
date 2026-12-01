# Leistungsdiagnose und lokale Aufzeichnung

## Einschalten

Die Diagnose ist optional. Sie schaltet keine Geräte, fragt keine zusätzlichen
Gerätewerte ab und schreibt keine Secrets, Attributinhalte, Reading-Werte oder
Befehlsargumente in die Messdateien. Gerätekennungen und Namen sind enthalten;
behandle die Dateien als private Betriebsdaten.

In FHEM:

```text
attr HA_Bridge bridgeDiagnostics 1
get HA_Bridge latency
```

Dateiaufzeichnung getrennt wählen:

```text
attr HA_Bridge bridgeDiagnosticLog slow
attr HA_Bridge bridgeDiagnosticLog all
attr HA_Bridge bridgeDiagnosticLog off
```

`slow` schreibt Auffälligkeiten, Fehler, Verbindungswechsel und alle 30 Sekunden
eine kleine Betriebszusammenfassung. `all` schreibt alle
erfassten Messungen und wechselt nach 30 Minuten automatisch auf `slow`.
Normale Reading-Nachrichten werden nur gezählt, ihre Inhalte nicht einzeln
aufgezeichnet. `bridgeDiagnosticLog` aktiviert die benötigten Messungen ebenfalls.
Zum vollständigen Abschalten beide Attribute auf `off` beziehungsweise `0` setzen.
Die Attributänderungen gelten ohne Neustart. Das Attribut `all` bleibt in der
Konfiguration stehen; der tatsächlich aktive Modus steht in `get latency`.

In HA: **FHEM Bridge → Zahnrad → Verbindung konfigurieren**. Dort Statistik und
Diagnosedatei wählen. **Leistungsdiagnose** ist der Hauptschalter pro HA-Hub.
Aus stoppt die HA-Messungen und das HA-Dateilog. Der gewählte Dateimodus bleibt
gespeichert und gilt beim Wiedereinschalten wieder. Mit aktiver Leistungsdiagnose
und Dateimodus `off` werden nur Statistiken geführt. Die vorhandene Datei bleibt
erhalten. Das Speichern kann den betroffenen Hub neu laden. Die
Entität **Leistungsdiagnose** zeigt die letzte Ping-Antwortzeit und die
Zusammenfassungen in ihren Attributen. Der Diagnosedownload enthält sie ebenfalls.
Die großen Statistikattribute werden nicht in die Recorder-Historie übernommen.

HA protokolliert die Verarbeitung des Bridge-Menüs, des Verbindungsformulars
und des Speicherns als getrennte `setup_timing`-Ereignisse. Ein durch geänderte
Verbindungseinstellungen ausgelöstes Neuladen trennt die Zeit vor dem Setup
(einschließlich Entladen) vom eigentlichen Setup. Die Vorlagenphase unterscheidet
mitgelieferte Vorlagen, Arbeitsdateien, Abgleich, Wartezeit rund um den
Executor-Aufruf sowie das Laden und Migrieren gespeicherter Regeln.
Bei aktivem Dateilog stehen die Dialogzeiten auch im Modus `slow` in der
Datei. Ohne Dateilog sind kurze Zeiten im Debug-Log von
`custom_components.fhem_bridge.config_flow.diagnostics` sichtbar.
Die Dialogzeiten beginnen beim Eintritt in den HA-Handler und enden mit
dessen Ergebnis. Browser-Rendering und die Wartezeit vor dem Handler sind
darin nicht enthalten.

## Messgrößen und Aussage

| Messgröße | Bedeutung |
| --- | --- |
| HA `request_rtt_ms`, nach Operation aufgeteilt | Zeit vom Start eines Aufrufs bis zur Verarbeitung seiner Antwort in HA |
| HA `fhem_processing_ms` | Von FHEM gemeldete Zeit bis zum Aufbau der Antwort; JSON-Kodierung und späteres Senden sind nicht vollständig enthalten |
| HA `transport_wait_ms` | Antwortzeit minus gemeldeter FHEM-Zeit; enthält weitere Verarbeitung und Wartezeit auf beiden Seiten, keine reine Netzwerklatenz |
| HA `ha_write_wait_ms` | Aufbau/Schreiben der Anfrage einschließlich `drain()`; keine Zustellbestätigung des entfernten Geräts |
| FHEM `request_ms`, nach wichtigen Operationen aufgeteilt | Dauer eines Anfragehandlers; keine physische Schaltzeit |
| `ha_loop_delay_ms`, `fhem_loop_delay_ms` | Verspätung einer einsekündigen Timerprüfung; kurze Blockierungen zwischen zwei Prüfungen können unentdeckt bleiben |
| FHEM `output_queue_ms` | Stichprobe vom Einreihen bis zur lokalen TLS-Socketübergabe; keine Bestätigung von HA |
| Durchsatz | Nachrichten/Bytes und Mittelwerte pro Sekunde seit Beginn des Messzeitraums |

Min/Max/Durchschnitt, letzter Wert, Messanzahl, Zeitpunkt des Maximums und
Überschreitungszähler gelten seit Diagnosebeginn oder bewusstem Zurücksetzen.
HA behält diese Statistik über Reconnects. Prozessneustart und Hub-Neuladen
beginnen einen neuen HA-Messzeitraum. FHEM führt seinen eigenen Messzeitraum;
HA-Zusammenfassungen in FHEM nennen ihren eigenen Beginn und ihr Alter.

Grenzen für Auffälligkeiten: FHEM-Anfragebearbeitung ab 50 ms, HA-Antwortzeit ab
250 ms, Schleifen- und Warteschlangenverzögerungen ab 100 ms. Timeouts und
Verbindungsfehler werden unabhängig davon erfasst. Eine langsame Bridge-Anfrage
kann über Operation und Definition zugeordnet werden. Die Blockierung durch ein
anderes FHEM-Modul wird damit allein nicht dessen Namen zugeordnet.

FHEM `get HA_Bridge latencyReset` beginnt einen neuen Statistikzeitraum.
Die HA-Schaltfläche **Diagnosestatistik zurücksetzen** setzt die HA-Statistik und
bei passender HABridge-Version auch die FHEM-Statistik zurück. Die Dateien bleiben
erhalten; Verbindungen werden dabei nicht neu geladen.

## Dateien und Ressourcenbegrenzung

- FHEM: `<global modpath>/log/HABridge-<Name>-<Port>.jsonl`.
- HA: `<config>/fhem_bridge_diagnostics/<Config-Entry-ID>.jsonl`.
- Je Datei höchstens 4 MiB; bis zu drei nummerierte Sicherungen, zusammen
  höchstens 16 MiB pro Bridge und Seite. Dateien werden mit privaten Rechten angelegt.
- Je Writer höchstens 256 KiB Warteschlange und höchstens 2 KiB pro Datensatz.
  Volle Puffer oder Schreibfehler verwerfen Diagnosedaten und zählen den Verlust.
  Ein fehlgeschlagenes Schreiben kann bereits an den Writer übergebene Daten
  betreffen; die Verlustzählung ist kein Beweis vollständiger Aufzeichnung.
- FHEM schreibt über einen eigenen, unmittelbar per `exec` gestarteten Perl-Prozess
  mit ausschließlich Writer-Aufgaben. Geerbte Netzwerkdeskriptoren werden roh
  geschlossen, ohne TLS-Shutdown. Der Hauptprozess schreibt nur nichtblockierend
  in eine Pipe und wartet nicht auf Dateizugriffe oder das Prozessende.
- HA schreibt in einem separaten Thread; die Warteschlangensperre umfasst nur
  kurze Speicheroperationen, nie Dateizugriffe. Ein blockierter Writer wird bei
  wiederholtem Start nicht durch weitere Threads ersetzt.
- Kein unbegrenztes Messarchiv im RAM: feste Anzahl von Summenstatistiken und
  höchstens 32 offene FHEM-Ausgabestichproben, maximal zehn neue pro Sekunde.
- Die einsekündigen Timer prüfen nur Zeit und Zähler. FHEM aktualisiert seine
  Übersicht alle 30 Sekunden ohne Reading-Ereignisse; HA nutzt den bestehenden
  Heartbeat für seine Übersicht und Pings. Die Diagnose ist kein Lastgenerator.

Writerfehler, aktive Aufzeichnungsart, Dateipfad, Pufferstand und Verlustzähler
stehen in den Diagnoseübersichten. Ein Writerfehler beendet die Dateiaufzeichnung,
nicht die Bridge-Verbindung. Vor erneutem Einschalten die Dateisystemursache
beheben; ein noch blockierter alter Writer kann einen Neustart der Aufzeichnung
verhindern. Die übrige Bridge arbeitet weiter.

## Offline auswerten

Messdateien beider Seiten einschließlich gewünschter Rotationen auf einen
Auswerterechner kopieren. Das Werkzeug kontaktiert keine laufenden Systeme:

```bash
python3 tools/analyze_bridge_diagnostics.py ha.jsonl fhem.jsonl
```

Ausgabe: Anzahl der Datensätze, ungültige/unvollständige Zeilen, Min/Max/Mittelwerte
für die langsamsten Geräte-/Operationsgruppen, die zwanzig langsamsten Messungen
und korrelierte Datensätze mit gleicher Sitzungs- und Anfragekennung.
Die Sitzung ist pro Verbindung eindeutig. Für zeitliche Vergleiche müssen die
Rechneruhren stimmen; Dauerwerte werden lokal monoton gemessen.
Die Analyse schreibt nichts in HA oder FHEM zurück.

## Aufzeichnung und Vollständigkeit

`traffic_summary` enthält alle 30 Sekunden lokale Nachrichten-/Bytezähler,
Intervallraten, Pufferstände und Verlustzähler; FHEM ergänzt ausgelassene Readings.
Die Zusammenfassung nutzt vorhandene Zeitgeber und löst keine Geräteabfragen aus.
HA-Anfragezeilen enthalten `write_wait_ms` für genau diese Anfrage.

Wenn nach vollem Puffer wieder geschrieben werden kann, dokumentiert
`diagnostic_gap` die Zahl neu verlorener Datensätze und den gesamten Verlustzähler.
Der Offline-Auswerter weist diese Verluste aus. Ein Absturz, dauerhaftes
Schreibproblem oder verworfene Restpuffer beim Abschalten können eine solche
Markierung verhindern: Keine Markierung ist kein Vollständigkeitsnachweis.

`import_started` und `import_complete` begrenzen den Import. Die Dauer reicht
vom Speichern der Auswahl bis zur bestätigten Registrierung der HA-Geräte und
aktiven Definitionen. Der Messbeginn überlebt ein Hub-Neuladen. Bereitschaft wird
am Ende des Setups, bei den bestehenden Statusabfragen und im Diagnose-Heartbeat
geprüft; die Messung enthält damit die Verzögerung bis zur nächsten Prüfung.
Ein unvollständiger Import erhält keinen fälschlichen Abschlussdatensatz.

## Darstellung der Zusammenfassung

`metrics` enthält ausschließlich Zeitmessungen, jeweils mit `unit: ms` und
unveränderten Min/Max/Durchschnittswerten. `counters` enthält Summen für Nachrichten,
Bytes und Fehler; `rates_per_second` enthält den Durchsatz. Für einzelne
Nachrichten wird kein bedeutungsloses Min/Max/AVG von jeweils 1 angezeigt.
FHEM formatiert `started_at`, `maximum_at` und den Zeitpunkt der letzten
Auffälligkeit als lesbare ISO-Zeitpunkte mit Zeitzone. Die maschinellen
Zeitstempel in den JSONL-Dateien bleiben unverändert.
