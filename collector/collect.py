#!/usr/bin/env python3
"""Frohnauer Radar – Collector.

Ruft die konfigurierten Quellen ab, filtert auf Frohnau und (je Quelle) Hermsdorf, ordnet Kategorie und Ort zu
und schreibt docs/data/meldungen.json und docs/data/status.json.

Aufruf:  python collector/collect.py [--no-geocode] [--only polizei]
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import geo  # noqa: E402
import sources  # noqa: E402
import textutil  # noqa: E402
from geo import Geocoder  # noqa: E402

ROOT = os.path.dirname(HERE)
SEEN_LIMIT = 5000
REPLACE_KINDS = ("viz_baustellen", "nina", "kalender", "veranstaltungsseite", "ekbo_wochen", "churchdesk_events", "jahresprogramm", "schulkalender", "vbb_stoerungen", "strassenbau_liste", "nolis_termine", "baustellen_bb", "autobahn", "museum", "tribe_events")  # Meldungen werden bei Erfolg komplett ersetzt
STATUS_REFRESH_HOURS = 6


# ------------------------------------------------------------------ Dateien
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _stable(obj):
    """Objekt ohne reine Zeitstempel – um unnötige Commits zu vermeiden."""
    if isinstance(obj, dict):
        return {k: _stable(v) for k, v in obj.items() if k not in ("generiert", "letzter_lauf", "dauer_s")}
    if isinstance(obj, list):
        return [_stable(v) for v in obj]
    return obj


def write_if_changed(path, obj, max_age_hours=None):
    """Schreibt JSON nur, wenn sich Inhalt (ohne Zeitstempel) geändert hat oder die Datei alt ist."""
    old = load_json(path, None)
    if old is not None and _stable(old) == _stable(obj):
        if max_age_hours is None:
            return False
        age = time.time() - os.path.getmtime(path)
        if age < max_age_hours * 3600:
            return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    return True


# ------------------------------------------------------------------ Meldungen aufbereiten
def make_id(source_id, uid):
    return "%s:%s" % (source_id, hashlib.sha1(uid.encode("utf-8")).hexdigest()[:12])


def build_item(source, raw, geocoder, cfg, now_iso):
    text_all = raw["titel"] + "\n" + raw["text"]
    category = textutil.classify(
        text_all,
        fallback=source.get("fallback_category", "oeffentlich"),
        force=source.get("force_category"),
        title=raw["titel"],
    )
    item = {
        "id": make_id(source["id"], raw["uid"]),
        "quelle": source["id"],
        "quelle_name": source["name"],
        "titel": raw["titel"],
        "text": textutil.snippet(raw["text"], 320),
        "url": raw["url"],
        "datum": raw["datum"],
        "kategorie": category,
        "ort": raw.get("ort"),
        "lat": raw.get("lat"),
        "lng": raw.get("lng"),
        "genauigkeit": "adresse" if raw.get("lat") is not None else "ortsteil",
        "abgerufen": now_iso,
    }
    orte = raw.get("orte") or source.get("orte") or ["frohnau"]
    item["orte"] = orte
    if raw.get("gueltig_bis"):
        item["gueltig_bis"] = raw["gueltig_bis"]
    if raw.get("fahrt_bis"):
        item["fahrt_bis"] = raw["fahrt_bis"]
    bauende = raw.get("laeuft_bis") or bauende_im_text(source, category, raw["titel"], raw["text"], raw["datum"])
    if bauende:
        item["laeuft_bis"] = bauende
    if "termine" in raw:  # schon von der Quelle geliefert (Veranstaltungskalender)
        termine = raw["termine"]
    elif wants_termine(source, category):
        termine = termine_im_text(source, text_all, raw["datum"])
    else:
        termine = []
    if termine:
        item["termine"] = termine
    if raw.get("termin_zeit"):
        item["termin_zeit"] = raw["termin_zeit"]
    if item["lat"] is None:
        # am_ort: Termin im Haus der Quelle, Straßennamen in Titel oder Text sind dann nur Thema
        place = None if raw.get("am_ort") else locate(raw["titel"] + "\n" + raw["text"], geocoder, orte, cfg, source.get("gebiet"))
        place = place or an_der_adresse(source, geocoder, orte, cfg)
        if place:
            item["lat"], item["lng"] = place["lat"], place["lng"]
            item["ort"] = place["ort"]
            item["genauigkeit"] = "adresse"
        elif source.get("ort_default"):  # Quelle gehört zu einem festen Ort (z. B. Schule): dort verorten, wenn der Text keine Straße nennt
            place = locate(source["ort_default"], geocoder)
            if place:
                item["lat"], item["lng"] = place["lat"], place["lng"]
                item["ort"] = place["ort"]
                item["genauigkeit"] = "adresse"
        elif source.get("fester_ort"):  # Einsatzort nicht genannt: an der Wache zeigen, mit entsprechendem Hinweis
            fest = source["fester_ort"]
            item["lat"], item["lng"], item["ort"], item["genauigkeit"] = fest["lat"], fest["lng"], fest["ort"], "wache"
        if item["lat"] is None and getattr(geocoder, "calls", 0) >= getattr(geocoder, "max_calls", 1e9):
            item["ort_offen"] = True  # Kontingent der Kartensuche war erschöpft: nächster Lauf versucht es erneut
        if item["lat"] is None and not item["ort"]:
            item["ort"] = " / ".join(cfg[o].get("name", o) for o in orte)
    return item


def an_der_adresse(source, geocoder, orte, cfg):
    """Sitz der Quelle (Verein, Museum) als Kartenpunkt, wenn die Meldung selbst keine Straße nennt."""
    adresse = source.get("adresse")
    res = geocoder.lookup(adresse["suche"], bbox=(source.get("gebiet") or cfg[orte[0]])["bbox"]) if adresse else None
    return {"lat": res["lat"], "lng": res["lng"], "ort": adresse["name"]} if res else None


def termine_im_text(source, text, datum):
    """termine = "einzeln": nur Beiträge mit genau einem Datum (Einladung), keine Jahresübersichten."""
    tage = textutil.find_event_dates(text, datum)
    return tage if source.get("termine") != "einzeln" or len(tage or []) == 1 else []


def bauende_im_text(source, category, titel, text, datum):
    """Bis wann läuft die Baustelle laut Artikel? Nur bei Verkehrsmeldungen aus Zeitungen und Pressemitteilungen."""
    if category != "verkehr" or source.get("kind") not in ("wordpress", "berlin_de_listing", "nolis", "gemeinde_baustellen"):
        return None
    return textutil.find_bauende(titel, text, datum)


def zusammenlegen(meldungen):
    """Derselbe Artikel aus zwei Quellen (z. B. Dorfzeitung Frohnau und Hermsdorf) wird einmal gezeigt,
    mit den Ortsteilen beider Fundstellen."""
    nach_url, out = {}, []
    for m in sorted(meldungen, key=lambda x: x["id"]):
        erste = nach_url.get(m["_artikel"]) if m.get("_artikel") else None
        if erste is None:
            if m.get("_artikel"):
                nach_url[m["_artikel"]] = m
            out.append(m)
            continue
        erste["orte"] = sorted(set(erste["orte"]) | set(m["orte"]))
        if str(m["_artikel"]).startswith("vbb|"):  # dieselbe Störung an zwei Bahnhöfen: beide nennen
            bahnhof = m["text"].split(" · ")[0]
            if bahnhof not in erste["text"].split(" · ")[0]:
                erste["text"] = erste["text"].replace(" · ", ", %s · " % bahnhof, 1)
        for k in ("laeuft_bis", "termine"):
            if m.get(k) and not erste.get(k):
                erste[k] = m[k]
    for m in out:
        m.pop("_artikel", None)
    return out


def wants_termine(source, category):
    """Termine im Text suchen? Nicht bei Polizei/Feuerwehr (Vorfälle), Warnungen und Baustellendaten."""
    if source.get("termine") is False or source.get("kind") in ("nina", "viz_baustellen"):
        return False
    return category not in ("polizei", "feuerwehr")


def locate(text, geocoder, orte=("frohnau",), cfg=None, gebiet=None):
    """Sucht Straßen/Orte im Text und geocodiert den ersten Treffer in den genannten Ortsteilen.
    gebiet = Nachbargemeinde der Quelle: Dann wird nur dort gesucht, nicht in Frohnau, Hermsdorf oder Glienicke."""
    if gebiet:
        for street, number in textutil.find_streets(text):
            for label in (["%s %s" % (street, number)] if number else []) + [street]:
                res = geocoder.lookup("%s, %s" % (label, gebiet["name"]), bbox=gebiet["bbox"])
                if res:
                    return {"lat": res["lat"], "lng": res["lng"], "ort": "%s, %s" % (label, gebiet["name"])}
        return None
    if "frohnau" in orte:
        for name in textutil.find_landmarks(text)[:1]:
            res = geocoder.lookup("%s, Berlin" % name)
            if res:
                return {"lat": res["lat"], "lng": res["lng"], "ort": name}
    for o in orte:  # feste Punkte aus der Konfiguration, z. B. S-Bahnhof Hermsdorf
        for name, (lat, lng) in ((cfg or {}).get(o, {}).get("landmarken") or {}).items():
            if name.lower() in text.lower():
                return {"lat": lat, "lng": lng, "ort": name}
    # Straßennamen ohne typische Endung ("Am Sandkrug") stehen je Ort in der Konfiguration
    besondere = [(n, None) for o in orte for n in (cfg or {}).get(o, {}).get("strassen", []) if re.search(r"\b%s\b" % re.escape(n), text)]
    for street, number in textutil.find_streets(text) + besondere:
        labels = (["%s %s" % (street, number)] if number else []) + [street]
        for label in labels:
            for o in orte:
                if o == "frohnau":
                    res = geocoder.lookup("%s, Frohnau, Berlin" % label)
                elif cfg[o].get("geo_name"):  # außerhalb Berlins; Straßen gleichen Namens in den Nachbarorten zählen nicht
                    res = geocoder.lookup("%s, %s" % (label, cfg[o]["geo_name"]), bbox=cfg[o]["bbox"])
                    if res and o not in geo.orte_am_punkt(res["lat"], res["lng"], cfg, [o]):
                        res = None
                else:
                    res = geocoder.lookup("%s, %s, Berlin" % (label, cfg[o]["name"]), bbox=cfg[o]["bbox"])
                if res:
                    return {"lat": res["lat"], "lng": res["lng"], "ort": label}
    return None


# ------------------------------------------------------------------ Hauptlauf
def run(config, out_dir, state_dir, only=None, geocode=True, ctx_factory=None, geocoder=None, now=None):
    now = now or datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    seen_path = os.path.join(state_dir, "seen.json")
    seen = load_json(seen_path, {})
    ctx = ctx_factory(config, seen) if ctx_factory else sources.Context(config, seen, now=now)
    geocoder = geocoder or Geocoder(
        os.path.join(state_dir, "geocache.json"),
        config["user_agent"],
        config["frohnau"]["bbox"],
        max_calls=config.get("max_geocode_calls_per_run", 20),
        enabled=geocode,
    )

    old_data = load_json(os.path.join(out_dir, "meldungen.json"), {})
    old_status = {s["id"]: s for s in load_json(os.path.join(out_dir, "status.json"), {}).get("quellen", [])}
    existing = {m["id"]: m for m in old_data.get("meldungen", [])}
    # Frühere Parserfehler (Titel war ein Sprunglink) bereinigen: Meldung verwerfen, Artikel erneut laden
    for mid in [k for k, m in existing.items() if str(m.get("titel", "")).startswith("Direkt zur ")]:
        seen.pop(existing[mid].get("url"), None)
        del existing[mid]

    status_list = []
    new_items = {}
    replace_sources = set()  # Quellen, deren Meldungen bei Erfolg komplett ersetzt werden (z. B. Baustellen)
    kept_sources = set()     # ersetzende Quellen, die in diesem Lauf übersprungen wurden: Bestand bleibt

    for source in config["sources"]:
        sid = source["id"]
        prev = old_status.get(sid, {})
        entry = {"id": sid, "name": source["name"], "url": source.get("url"), "hinweis": source.get("note")}
        if only and sid != only:
            entry.update(prev)
            entry.update({"id": sid, "name": source["name"], "url": source.get("url"), "hinweis": source.get("note")})
            status_list.append(entry)
            continue
        interval = source.get("min_interval_minutes")
        last_ok = prev.get("zuletzt_ok")
        entry["rev"] = source.get("rev")
        # Gedrosselt wird nur, wenn die Quelle an ist und seit dem letzten Lauf nicht umgebaut wurde ("rev")
        if (interval and last_ok and prev.get("status") == "ok" and source.get("enabled", True)
                and prev.get("rev") == source.get("rev")):
            try:
                age_min = (now - datetime.strptime(last_ok, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() / 60
            except ValueError:
                age_min = None
            if age_min is not None and 0 <= age_min < interval:  # noch frisch: Quelle diesmal überspringen
                entry.update(prev)
                entry.update({"id": sid, "name": source["name"], "url": source.get("url"), "hinweis": source.get("note")})
                status_list.append(entry)
                if source["kind"] in REPLACE_KINDS:
                    kept_sources.add(sid)
                continue
        if not source.get("enabled", True) or source["kind"] not in sources.FETCHERS:
            entry.update({"status": "deaktiviert", "gefunden": 0, "relevant": 0, "zuletzt_ok": prev.get("zuletzt_ok")})
            status_list.append(entry)
            continue
        started = time.time()
        try:
            raw_items, stats = sources.FETCHERS[source["kind"]](source, ctx)
            entry.update(stats)
            entry.update({"status": "ok", "fehler": None, "zuletzt_ok": now_iso})
            if source["kind"] in REPLACE_KINDS:
                replace_sources.add(sid)
            for raw in raw_items:
                if not raw.get("titel"):
                    continue
                item = build_item(source, raw, geocoder, config, now_iso)
                if source["kind"] in ("kalender", "veranstaltungsseite", "ekbo_wochen", "churchdesk_events", "jahresprogramm", "schulkalender", "vbb_stoerungen", "nolis_termine", "autobahn", "museum", "tribe_events") and item["id"] in existing:
                    item["datum"] = existing[item["id"]]["datum"]  # Zeitpunkt der ersten Sichtung behalten
                new_items[item["id"]] = item
        except Exception as exc:  # eine kaputte Quelle darf den Lauf nicht stoppen
            entry.update({
                "status": "fehler", "fehler": ("%s: %s" % (type(exc).__name__, exc))[:300],
                "gefunden": prev.get("gefunden", 0), "relevant": prev.get("relevant", 0),
                "zuletzt_ok": prev.get("zuletzt_ok"),
            })
        entry["dauer_s"] = round(time.time() - started, 1)
        entry["letzter_lauf"] = now_iso
        status_list.append(entry)

    # Zusammenführen
    merged = {}
    by_id = {src["id"]: src for src in config["sources"]}
    for entry in status_list:
        entry["orte"] = by_id[entry["id"]].get("orte") or ["frohnau"]
    cutoff = (now - timedelta(days=config.get("retention_days", 120))).strftime("%Y-%m-%d")
    for mid, item in existing.items():
        if item["quelle"] in replace_sources and item["quelle"] not in kept_sources:
            continue
        laeuft_noch = (item.get("laeuft_bis") or item.get("gueltig_bis") or "")[:10] >= now_iso[:10]
        if item["datum"][:10] < cutoff and not laeuft_noch:  # laufende Baustellen bleiben, auch wenn die Meldung alt ist
            continue
        src = by_id.get(item["quelle"])
        if src is not None and src.get("kind") == "wordpress" and sources.ausgeblendet(item, src):
            continue  # inzwischen ausgeschlossen
        if src is not None:  # Kategorie mit der aktuellen Logik neu bestimmen
            item["kategorie"] = textutil.classify(
                item["titel"] + "\n" + item.get("text", ""),
                fallback=src.get("fallback_category", "oeffentlich"),
                force=src.get("force_category"),
                title=item["titel"],
            )
            if textutil.keine_strasse(item.get("ort")):  # frühere Fehlverortung (z. B. "Läufer"): neu suchen
                place = locate(item["titel"] + "\n" + item.get("text", ""), geocoder, item.get("orte") or ["frohnau"], config, src.get("gebiet"))
                item["lat"], item["lng"] = (place["lat"], place["lng"]) if place else (None, None)
                item["ort"] = place["ort"] if place else " / ".join(config[o].get("name", o) for o in item.get("orte") or ["frohnau"])
                item["genauigkeit"] = "adresse" if place else "ortsteil"
            if item.get("ort_offen") and geocoder.calls < geocoder.max_calls:
                place = locate(item["titel"] + "\n" + item.get("text", ""), geocoder, item.get("orte") or ["frohnau"], config, src.get("gebiet")) \
                    or an_der_adresse(src, geocoder, item.get("orte") or ["frohnau"], config)
                if place:
                    item.update({"lat": place["lat"], "lng": place["lng"], "ort": place["ort"], "genauigkeit": "adresse"})
                if place or geocoder.calls < geocoder.max_calls:
                    del item["ort_offen"]
            if "laeuft_bis" not in item:  # Bestand: aus Titel und gespeichertem Auszug nachrüsten
                bauende = bauende_im_text(src, item["kategorie"], item["titel"], item.get("text", ""), item["datum"])
                if bauende:
                    item["laeuft_bis"] = bauende
            if "termine" not in item:  # Bestand ohne Terminfeld einmalig nachrüsten (aus dem gespeicherten Auszug)
                if wants_termine(src, item["kategorie"]):
                    item["termine"] = termine_im_text(src, item["titel"] + "\n" + item.get("text", ""), item["datum"]) or []
                else:
                    item["termine"] = []
                if not item["termine"]:
                    del item["termine"]
        item.setdefault("orte", ["frohnau"])  # Bestand aus der Zeit vor Hermsdorf
        merged[mid] = item
    merged.update({k: v for k, v in new_items.items()
                   if v["quelle"] in replace_sources or v["datum"][:10] >= cutoff})
    for item in merged.values():
        if (by_id.get(item["quelle"]) or {}).get("kind") in ("wordpress", "berlin_de_listing"):
            item["_artikel"] = item["url"]
        elif (by_id.get(item["quelle"]) or {}).get("kind") == "nina":  # dieselbe Warnung für Berlin und Oberhavel
            item["_artikel"] = "nina|%s|%s" % (item["titel"], item["datum"])
        elif (by_id.get(item["quelle"]) or {}).get("kind") == "vbb_stoerungen":
            teile = item.get("text", "").split(" · ")
            if len(teile) > 1 and teile[1].startswith("Linien "):  # amtlicher Hinweis; Ausfälle und Verspätungen gelten je Bahnhof
                item["_artikel"] = "vbb|%s|%s" % (item["titel"], " · ".join(teile[2:])[:150])
    meldungen = sorted(zusammenlegen(merged.values()), key=lambda m: m["datum"], reverse=True)

    # Zustand bereinigen und speichern
    if len(seen) > SEEN_LIMIT:
        for url, _ in sorted(seen.items(), key=lambda kv: kv[1].get("t", ""))[: len(seen) - SEEN_LIMIT]:
            del seen[url]
    os.makedirs(state_dir, exist_ok=True)
    with open(seen_path, "w", encoding="utf-8") as fh:
        json.dump(seen, fh, ensure_ascii=False, indent=0, sort_keys=True)
    geocoder.save()

    if getattr(ctx, "haltestellen", None):
        write_if_changed(os.path.join(out_dir, "haltestellen.json"),
                         {"haltestellen": ctx.haltestellen, "generiert": now_iso, "quelle": "VBB über transport.rest"})
    if getattr(ctx, "feste_orte", None):
        write_if_changed(os.path.join(out_dir, "orte_osm.json"),
                         dict(ctx.feste_orte, generiert=now_iso, quelle="OpenStreetMap-Mitwirkende (ODbL)"))
    changed_data = write_if_changed(
        os.path.join(out_dir, "meldungen.json"),
        {"generiert": now_iso, "anzahl": len(meldungen), "meldungen": meldungen},
    )
    changed_status = write_if_changed(
        os.path.join(out_dir, "status.json"),
        {"letzter_lauf": now_iso, "quellen": status_list},
        max_age_hours=STATUS_REFRESH_HOURS,
    )
    return {"meldungen": len(meldungen), "neu": len(new_items), "status": status_list,
            "geschrieben": changed_data or changed_status}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.path.join(HERE, "config.json"))
    parser.add_argument("--out", default=os.path.join(ROOT, "docs", "data"))
    parser.add_argument("--state", default=os.path.join(HERE, "state"))
    parser.add_argument("--no-geocode", action="store_true", help="Geocoding überspringen")
    parser.add_argument("--only", help="nur diese Quelle (id) abrufen")
    args = parser.parse_args(argv)
    config = load_json(args.config, None)
    if not config:
        print("Konfiguration nicht lesbar:", args.config, file=sys.stderr)
        return 2
    result = run(config, args.out, args.state, only=args.only, geocode=not args.no_geocode)
    print("Meldungen gesamt: %d, neu/aktualisiert: %d" % (result["meldungen"], result["neu"]))
    for s in result["status"]:
        line = "  %-12s %-12s gefunden=%s relevant=%s" % (s["id"], s["status"], s.get("gefunden", "-"), s.get("relevant", "-"))
        if s.get("fehler"):
            line += "  FEHLER: %s" % s["fehler"]
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
