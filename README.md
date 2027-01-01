# Frohnauer Radar

Lokale Meldungen aus Berlin-Frohnau, Berlin-Hermsdorf und Glienicke/Nordbahn auf einer Karte – nach dem Vorbild des Düsseldorfer Radars.
Polizei, Bezirksamt, Dorfzeitung und Baustellen werden automatisch gesammelt, kategorisiert und verortet.

## Architektur

```
Quellen ──► Collector (Python, alle 15 Min.) ──► docs/data/*.json ──► statische Karte (GitHub Pages)
```

- `collector/` – Python (nur Standardbibliothek). Holt Meldungen, filtert auf Bezug zu den drei Orten, ordnet Kategorien zu, verortet über Nominatim (OpenStreetMap).
- `docs/` – statische Seite (Leaflet + OSM). Lädt nur die JSON-Dateien, fragt nie Quellen direkt ab.
- `.github/workflows/update.yml` – Cron alle 15 Minuten: Tests, Collector, Commit bei Änderungen, Deploy auf Pages.

Gezeigt werden nur Titel, Kurzauszug und Link zur Originalquelle. Meldungen ohne erkennbare Straße bekommen **keinen** erfundenen Punkt, sondern erscheinen gesammelt unter dem „?“-Marker.

## Einrichten

1. Repo auf GitHub pushen (`main`).
2. *Settings → Pages → Source: GitHub Actions*.
3. *Actions → „Radar aktualisieren und veröffentlichen“ → Run workflow* (einmal manuell).
4. Nach dem ersten Lauf den Tab **Quellen** in der App prüfen: Dort steht je Quelle „aktiv“ oder der Fehler.

Hinweis: GitHub pausiert geplante Workflows nach 60 Tagen ohne Repo-Aktivität. Dann unter *Actions* wieder aktivieren. Pages ist im kostenlosen Tarif nur bei öffentlichen Repos verfügbar.

## Lokal ausführen

```
python collector/collect.py            # alle Quellen
python collector/collect.py --no-geocode --only polizei
python -m http.server -d docs 8000     # http://localhost:8000
python -m unittest discover -s collector/tests
```

## Quellen anpassen

Alles steht in `collector/config.json` (URLs, Kategorien, Keywords). Neue Quelle: Eintrag ergänzen und, falls nötig, einen Fetcher in `collector/sources.py` registrieren.
Die Adressen von Bezirksamt, Dorfzeitung und VIZ-Baustellen sind noch nicht im Live-Betrieb geprüft. Feuerwehr und S-Bahn sind deaktiviert, weil keine offene Schnittstelle bekannt ist.

## Orte

Jede Meldung trägt ein Feld `orte` (`frohnau`, `hermsdorf`, `glienicke` oder mehrere). Die drei Schalter oben in der App filtern danach.

- Suchwörter, Straßen und Ortsgrenze je Ort stehen in `collector/config.json` unter `frohnau`, `hermsdorf` und `glienicke`. `ignorieren` nennt Namen, die nicht zählen (z. B. Hermsdorfer Straße in Wittenau).
- Eine Quelle sucht nur in den Orten, die sie unter `"orte"` nennt. Ohne Angabe gilt Frohnau.
- Glienicke/Nordbahn liegt in Brandenburg und hat eigene Quellen: Gemeinde (Verkehrsmeldungen, Aktuelles, Veranstaltungen), Polizei Brandenburg, Freiwillige Feuerwehr, Landkreis Oberhavel, NINA für Oberhavel und die Dorfzeitung (Schlagwort). Aus Berlin suchen Polizei, Bezirksamt, RAZ und VIZ mit.
- Vereine und Kultur: `museum_reinickendorf`, `vfb_hermsdorf`, `vfb_hermsdorf_termine` (Hermsdorf) und `sv_glienicke` (Glienicke). Nennt ein Beitrag keine Straße, steht er am Sitz der Quelle (`adresse`). `ausschliessen` (Titel) und `ohne_schlagworte` blenden Festtagsgrüße, Nachrufe und Spielberichte aus.
- Störungen bei S-Bahn und Bus blendet die App nach der letzten betroffenen Fahrt (`fahrt_bis`) oder dem amtlichen Ende (`gueltig_bis`) aus. Ist der letzte Stand älter als 60 Minuten (`STOERUNG_MAX_MIN` in `docs/app.js`), verschwinden auch die ohne amtliches Ende und ein Hinweis erscheint.
- `bvv` liest die Pressemitteilungen der Bezirksverordnetenversammlung für alle drei Orte. Anträge und Drucksachen fehlen, weil das Sitzungssystem von außen nicht erreichbar war.
- Gesucht wird nach „Glienicke/Nordbahn“, nicht nach „Glienicke“ allein, sonst kämen Glienicker Brücke, Groß Glienicke und andere dazu.
- Meldet `polizei_bb` dauerhaft einen Fehler, zeigt die Polizeiseite dem Collector eine Sicherheitsabfrage. Diese wird nicht umgangen.
- Baustellen auf Bundes-, Landes- und Kreisstraßen liefert `baustellen_bb` aus dem Geoportal Brandenburg (Landesbetrieb Straßenwesen Brandenburg, Lizenz dl-de/by-2-0), im Umkreis von 5 km um Glienicke (`umkreis_m`). Liegt eine Baustelle außerhalb der drei Orte, aber höchstens 1,5 km vor der Ortsgrenze (`zuordnung_m`), zählt sie auch für Frohnau oder Hermsdorf.
- Kleinere Baustellen in Brandenburg: `hohen_neuendorf` und `muehlenbecker_land` übernehmen aus den Nachrichten der Gemeinden nur Beiträge zu Bauarbeiten und Sperrungen (`_BAUTHEMA_RE`). Straßen werden nur in der genannten Gemeinde gesucht (`gebiet`). `autobahn` liest die offene Schnittstelle der Autobahn GmbH für A111 und A10 im `ausschnitt`. `sbahn_bus_glienicke` zeigt Umleitungen und Störungen der Busse 806, 809 und 810.
- VIZ-Baustellen werden nach ihrem Punkt zugeordnet. Bis 300 m an der Ortsgrenze zählen sie für beide.
- Ortsgrenzen: vereinfachte Postleitzahlgebiete 13465 und 13467 (github.com/funkeinteraktiv/Berlin-Geodaten, Public Domain).

## Neu seit dem letzten Besuch

Die App merkt sich je Browser (`localStorage`, `frohnau-radar-besuch`), welche Meldungen schon da waren. Neue tragen „NEU“ und einen gelben Punkt auf der Karte. Nach 30 Minuten Pause (`BESUCH_PAUSE_MIN`) beginnt ein neuer Besuch. Es wird nichts an einen Server gesendet.

## Filter zurücksetzen

„↺ Zurücksetzen“ erscheint, sobald etwas gefiltert ist, und stellt alle Orte, alle Kategorien, 30 Tage, leere Suche und die ganze Karte wieder her. „✨ neu“ ist ein Schalter: Ein zweiter Druck stellt den Zustand davor wieder her. Filter ohne eigenen Knopf (Gruppe, Sammelpunkt) stehen als Hinweis auch auf der Karte.

## Baustellen

- Der Zeitraum „Heute“ zeigt nur Meldungen und Termine mit dem heutigen Datum, dazu gültige Warnungen und Störungen.
- Laufende Baustellen bleiben in allen anderen Zeiträumen sichtbar. Das Ende kommt von VIZ, vom Straßenbauamt oder aus dem Artikeltext („bis Ende 2027“, „dauert etwa acht Wochen“) und steht im Feld `laeuft_bis` bzw. `gueltig_bis`.
- Die Jahreslisten des Bezirksamts werden seitenweise gelesen (`page_param`, `max_pages`), beim ersten Mal bis 200 Tage zurück.
- Die Übersicht des Straßenbauamts zeigt auch fertige Vorhaben. Übernommen wird nur, was laut Plan noch nicht beendet ist.

## Apotheken und Ladesäulen

- Frohnau: von Hand gepflegt in `docs/data/orte.json`.
- Schalter „Haltestellen“: Die Quelle `haltestellen` holt einmal pro Woche alle Haltestellen der drei Orte vom VBB (`docs/data/haltestellen.json`). Die Abfahrten lädt der Browser erst beim Antippen einer Haltestelle.
- Hermsdorf und Glienicke: Die Quelle `osm_orte` fragt einmal pro Woche OpenStreetMap ab (Overpass) und schreibt `docs/data/orte_osm.json`.

## Regelmäßig aktualisieren

GitHub lässt geplante Läufe häufig aus. Ein externer Zeitgeber (z. B. cron-job.org) startet den Workflow zuverlässig:

- Adresse: `https://api.github.com/repos/chrnitz/frohnau-radar/actions/workflows/update.yml/dispatches`, Methode `POST`, Inhalt `{"ref":"main"}`
- Kopfzeilen: `Accept: application/vnd.github+json` und `Authorization: Bearer <Token>`
- Token: Fine-grained, nur dieses Repository, nur „Actions: Read and write“, mit Ablaufdatum. Der Token gehört niemals in dieses Repository.

## Rechtliches

Inhalte gehören den jeweiligen Herausgebern; das Radar verlinkt nur. Nutzungsbedingungen der Quellen beachten, Nominatim-Limit (1 Anfrage/Sek.) wird eingehalten. Polizeimeldungen werden nur verkürzt wiedergegeben. Keine Gewähr. Im Notfall: 110 / 112.
