# Frohnauer Radar

Lokale Meldungen aus Berlin-Frohnau und Berlin-Hermsdorf auf einer Karte – nach dem Vorbild des Düsseldorfer Radars.
Polizei, Bezirksamt, Dorfzeitung und Baustellen werden automatisch gesammelt, kategorisiert und verortet.

## Architektur

```
Quellen ──► Collector (Python, alle 15 Min.) ──► docs/data/*.json ──► statische Karte (GitHub Pages)
```

- `collector/` – Python (nur Standardbibliothek). Holt Meldungen, filtert auf Bezug zu Frohnau oder Hermsdorf, ordnet Kategorien zu, verortet über Nominatim (OpenStreetMap).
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

## Ortsteile

Jede Meldung trägt ein Feld `orte` (`["frohnau"]`, `["hermsdorf"]` oder beide). Die zwei Schalter oben in der App filtern danach.

- Suchwörter, Straßen und Ortsgrenze je Ortsteil stehen in `collector/config.json` unter `frohnau` und `hermsdorf`. `ignorieren` nennt Namen, die nicht zählen (z. B. Hermsdorfer Straße in Wittenau).
- Eine Quelle sucht nur dann in beiden Ortsteilen, wenn sie `"orte": ["frohnau", "hermsdorf"]` hat. Ohne Angabe gilt Frohnau.
- VIZ-Baustellen werden nach ihrem Punkt zugeordnet. Bis 300 m an der Ortsgrenze zählen sie für beide.
- Ortsgrenzen: vereinfachte Postleitzahlgebiete 13465 und 13467 (github.com/funkeinteraktiv/Berlin-Geodaten, Public Domain).

## Baustellen

- Laufende Baustellen bleiben in jedem Zeitraum sichtbar. Das Ende kommt von VIZ, vom Straßenbauamt oder aus dem Artikeltext („bis Ende 2027“, „dauert etwa acht Wochen“) und steht im Feld `laeuft_bis` bzw. `gueltig_bis`.
- Die Jahreslisten des Bezirksamts werden seitenweise gelesen (`page_param`, `max_pages`), beim ersten Mal bis 200 Tage zurück.
- Die Übersicht des Straßenbauamts zeigt auch fertige Vorhaben. Übernommen wird nur, was laut Plan noch nicht beendet ist.

## Apotheken und Ladesäulen

- Frohnau: von Hand gepflegt in `docs/data/orte.json`.
- Hermsdorf: Die Quelle `osm_orte` fragt einmal pro Woche OpenStreetMap ab (Overpass) und schreibt `docs/data/orte_osm.json`.

## Rechtliches

Inhalte gehören den jeweiligen Herausgebern; das Radar verlinkt nur. Nutzungsbedingungen der Quellen beachten, Nominatim-Limit (1 Anfrage/Sek.) wird eingehalten. Polizeimeldungen werden nur verkürzt wiedergegeben. Keine Gewähr. Im Notfall: 110 / 112.
